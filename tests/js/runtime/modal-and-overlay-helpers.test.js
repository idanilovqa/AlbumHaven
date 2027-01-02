const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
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
  'modal-and-overlay-helpers.js',
);
const helperSource = fs.readFileSync(helperPath, 'utf8');
const buttonComponentPath = path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'js', 'button-component.js');
const galleryMainComponentsPath = path.join(path.dirname(helperPath), 'gallery-main-components.js');
const galleryMainComponentsSource = fs.readFileSync(galleryMainComponentsPath, 'utf8');
const ratingsAndLoveSource = fs.readFileSync(path.join(path.dirname(helperPath), 'ratings-and-love.js'), 'utf8');
const albumArtboxSource = fs.readFileSync(path.join(path.dirname(helperPath), 'album-artbox.js'), 'utf8');
const bootstrapGalleryHandlersSource = fs.readFileSync(
  path.join(path.dirname(helperPath), 'bootstrap-gallery-event-handlers.js'),
  'utf8',
);
const compactTableSource = fs.readFileSync(
  path.join(path.dirname(helperPath), 'compact-data-table.js'),
  'utf8',
);
const trackSourceSource = fs.readFileSync(
  path.join(path.dirname(helperPath), 'player-track-source.js'),
  'utf8',
);
const albumTrackTableSource = fs.readFileSync(
  path.join(path.dirname(helperPath), 'album-track-table.js'),
  'utf8',
);
const appChromeCssSource = fs.readFileSync(
  path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'css', 'app-chrome.css'),
  'utf8',
);
const indexTemplateSource = fs.readFileSync(
  path.join(__dirname, '..', '..', '..', 'music_app', 'templates', 'index.html'),
  'utf8',
);

class FakeClassList {
  constructor() {
    this.values = new Set();
  }

  add(...tokens) {
    tokens.forEach((token) => this.values.add(token));
  }

  remove(...tokens) {
    tokens.forEach((token) => this.values.delete(token));
  }

  contains(token) {
    return this.values.has(token);
  }
}

class FakeElement {
  constructor(id = '') {
    this.id = id;
    this.attributes = {};
    this.hidden = true;
    this.dataset = {};
    this.style = {};
    this.classList = new FakeClassList();
    this.clientWidth = 0;
    this.clientHeight = 0;
    this.offsetWidth = 0;
    this.offsetHeight = 0;
    this.offsetTop = 0;
    this.offsetLeft = 0;
    this.offsetParent = null;
    this.children = [];
  }

  getAttribute(name) {
    return this.attributes[name] || '';
  }

  setAttribute(name, value) {
    this.attributes[name] = String(value);
  }

  removeAttribute(name) {
    delete this.attributes[name];
  }

  appendChild(child) {
    this.children.push(child);
    return child;
  }

  querySelector(selector) {
    if (selector === '.cover') {
      return this.cover || null;
    }
    return null;
  }
}

function loadHelper() {
  const preloaders = [];
  class FakePreloader {
    constructor() {
      this.onload = null;
      this.onerror = null;
      this.src = '';
      this.decodePromise = new Promise((resolve, reject) => {
        this.resolveDecode = resolve;
        this.rejectDecode = reject;
      });
      preloaders.push(this);
    }

    decode() {
      return this.decodePromise;
    }
  }
  const viewport = new FakeElement('albums-viewport');
  viewport.clientWidth = 900;
  viewport.clientHeight = 620;
  const scroll = new FakeElement('albums-scroll');
  const glow = new FakeElement('gallery-focus-glow');
  const elementsById = {
    'albums-viewport': viewport,
    'albums-scroll': scroll,
    'gallery-focus-glow': glow,
  };
  const body = new FakeElement('body');
  body.appendChild = (child) => {
    if (child?.id) {
      elementsById[child.id] = child;
    }
    body.children.push(child);
    return child;
  };
  const rafQueue = [];
  const context = {
    isMobileClient: () => false,
    usesMobilePageLayout: () => false,
    Date: { now() { return context.__now; } },
    __now: 1800000,
    Image: FakePreloader,
    HTMLElement: FakeElement,
    HTMLImageElement: FakeElement,
    document: {
      documentElement: {
        getAttribute() { return null; },
      },
      getElementById(id) {
        return elementsById[id] || null;
      },
      body,
      createElement(tagName) {
        return new FakeElement(tagName);
      },
    },
    window: {
      AlbumHavenCapabilities: { isCurrentLibraryOwner: () => true },
    },
    state: {
      gallery: {
        focusedAlbumGlowCard: null,
        pendingAlbumGlowCard: null,
        focusGlowRaf: 0,
        focusGlowKey: '',
        focusGlowVisible: false,
      },
      ui: {},
      lightbox: {},
      coverLookup: {
        optimisticAlbumCovers: {},
      },
      coverRefreshTokens: {},
      coverFailures: {
        localDisplayPaths: {},
      },
      modalReleases: [],
      modalReleaseIndex: 0,
      utility: {},
      view: {},
      player: { current: null },
    },
    scheduleBrowserAnimationFrame(callback) {
      rafQueue.push(callback);
      return rafQueue.length;
    },
    cancelBrowserAnimationFrame() {},
    scheduleBrowserTimeout(callback, delay = 0) {
      if (delay >= 8000) return 1;
      if (typeof callback === 'function') {
        callback();
      }
      return 1;
    },
    clearBrowserTimeout() {
      return true;
    },
    escapeHtml(value) {
      return String(value ?? '');
    },
    formatTrackDuration(value) {
      const seconds = Math.max(0, Math.floor(Number(value) || 0));
      return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`;
    },
    formatAlbumDuration(value) {
      const seconds = Math.max(0, Math.floor(Number(value) || 0));
      return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`;
    },
    buildGalleryRatingHtml(config = {}) {
      return `<div class="rating-row ${config.className || ''}" aria-label="${config.label || ''}">${config.value}/${config.maximum}</div>`;
    },
    getPlayerPlaybackSnapshot() {
      return { paused: true, ended: true, currentTime: 0, duration: 0 };
    },
    formatLoopTime(value) {
      return String(value ?? 0);
    },
    getProblematicAlbumForTrackPath() {
      return null;
    },
    buildProblematicAlbumTrackPathIndex() {
      return new Map();
    },
    getCurrentGalleryPreferenceArtist() {
      return '';
    },
    getCombineSimilarArtistsPreference() {
      return false;
    },
    normalizeVisibleLibraryCategorySelection(categories) {
      return Array.isArray(categories) && categories.length
        ? categories
        : ['main_library', 'hoard', 'new_arrivals'];
    },
    flattenVisibleAlbums() {
      return [];
    },
    compareAlbumVariants() {
      return 0;
    },
    getAlbumPathSignature() {
      return '';
    },
    buildRemoteCoverLookupImageUrl() {
      return '';
    },
    getAlbumIdentity(album) {
      return String(album?.key || '');
    },
    __activatedSurfaces: [],
    __clearedSurfaces: [],
    activateTriggerSurface(surface, close) {
      context.__activatedSurfaces.push({ surface, close });
    },
    clearTriggerAnchor(surface) {
      context.__clearedSurfaces.push(surface);
    },
    ButtonComponent: require(buttonComponentPath),
    getLocalStorageItem: () => null,
  };

  vm.createContext(context);
  vm.runInContext(compactTableSource, context, {
    filename: path.join(path.dirname(helperPath), 'compact-data-table.js'),
  });
  vm.runInContext(trackSourceSource, context, {
    filename: path.join(path.dirname(helperPath), 'player-track-source.js'),
  });
  vm.runInContext(albumTrackTableSource, context, {
    filename: path.join(path.dirname(helperPath), 'album-track-table.js'),
  });
  vm.runInContext(ratingsAndLoveSource, context);
  vm.runInContext(albumArtboxSource, context, {
    filename: path.join(path.dirname(helperPath), 'album-artbox.js'),
  });
  vm.runInContext(helperSource, context, { filename: helperPath });
  // saved-lists.js owns the menus' "Send to" item (savedLists.spec.js covers it in a browser).
  context.installSendToList ??= () => {};
  context.sendToListItemHtml ??= () => '';
  context.songEntriesOfRows ??= () => [];
  context.albumEntries ??= () => [];
  context.__preloaders = preloaders;
  return {
    context,
    viewport,
    scroll,
    glow,
    flushAnimationFrame() {
      const callback = rafQueue.shift();
      if (callback) callback();
    },
  };
}

test('non-album tracks follow the displayed artist family instead of a retained root list', () => {
  const { context } = loadHelper();
  const tracks = [
    { artist: 'Neal Morse', title: 'Solo track' },
    { artist: 'Flying Colors', title: 'Family track' },
    { artist: 'Folkstone', title: 'Unrelated track' },
  ];
  context.state.view = {
    selected_artist: 'Neal Morse',
    related_artists: ['Flying Colors'],
    non_album_tracks: tracks,
  };
  assert.deepEqual(Array.from(context.getVisibleNonAlbumTracks()), tracks.slice(0, 2));
  context.state.view.non_album_tracks = [tracks[2]];
  assert.equal(context.getVisibleNonAlbumTracks().length, 0);
});

// The Loose Tracks page header is the shared Gallery Bar (album-details-components.js
// builds it with gallery-main-components.js), loaded here as the page loads it.
function loadLooseTracksHeaderOwners(context) {
  vm.runInContext(galleryMainComponentsSource, context, { filename: galleryMainComponentsPath });
  const albumDetailsComponentsPath = path.join(path.dirname(helperPath), 'album-details-components.js');
  vm.runInContext(fs.readFileSync(albumDetailsComponentsPath, 'utf8'), context, {
    filename: albumDetailsComponentsPath,
  });
}

test('populated Loose Tracks paints before deferred table enhancements run', () => {
  const { context, flushAnimationFrame } = loadHelper();
  loadLooseTracksHeaderOwners(context);
  const overlay = new FakeElement('non-album-modal');
  const header = new FakeElement('non-album-modal-header');
  const table = new FakeElement('non-album-modal-table');
  const summary = new FakeElement('summary');
  const trackTable = new FakeElement('track-table');
  const details = new FakeElement('details');
  const calls = [];

  overlay.addEventListener = () => {};
  overlay.querySelector = () => null;
  overlay.classList.toggle = () => {};
  details.open = true;
  details.querySelector = () => summary;
  details.closest = () => trackTable;
  details.addEventListener = () => calls.push('collapsible');
  trackTable.querySelector = () => null;
  trackTable.classList.toggle = () => calls.push('collapsed-state');
  table.querySelectorAll = () => [details];
  context.document.querySelectorAll = () => [];
  context.document.addEventListener = () => {};
  context.document.removeEventListener = () => {};
  context.document.body.appendChild(overlay);
  context.document.body.appendChild(header);
  context.document.body.appendChild(table);
  context.buildLooseTracksHeaderActionsHtml = () => '';
  context.syncAlbumTrackCreditMotion = () => calls.push('credit-motion');
  context.attachSharedPlayer = () => calls.push('shared-player');
  context.URL = URL;
  context.state.view.library_non_album_tracks = [{
    path: 'D:/Music/Loose.flac',
    title: 'Loose',
    artist: 'Artist',
    duration_seconds: 60,
    exception_type: 'Interview',
  }];
  context.state.view.library_non_album_tracks_hydrated_scope = context.getLibraryNonAlbumScopeKey();

  context.openNonAlbumModal({ libraryWide: true });

  assert.equal(overlay.hidden, false);
  assert.match(table.innerHTML, /Loose/);
  assert.deepEqual(calls, []);

  flushAnimationFrame();

  assert.deepEqual(calls, []);

  flushAnimationFrame();

  assert.deepEqual(calls, [
    'credit-motion',
    'collapsed-state',
    'collapsible',
    'shared-player',
  ]);
});

test('an artist Loose Tracks Back takes the shared page Back slot, not a header row of its own', () => {
  const { context } = loadHelper();
  loadLooseTracksHeaderOwners(context);
  const overlay = new FakeElement('non-album-modal');
  const header = new FakeElement('non-album-modal-header');
  const table = new FakeElement('non-album-modal-table');
  overlay.addEventListener = () => {};
  overlay.querySelector = () => null;
  overlay.classList.toggle = () => {};
  table.querySelectorAll = () => [];
  context.document.querySelectorAll = () => [];
  context.document.addEventListener = () => {};
  context.document.removeEventListener = () => {};
  context.document.body.appendChild(overlay);
  context.document.body.appendChild(header);
  context.document.body.appendChild(table);
  context.buildLooseTracksHeaderActionsHtml = () => '';
  context.URL = URL;
  context.state.view.selected_artist = 'E2E Rarity Artist';
  context.state.view.non_album_tracks_deferred = false;
  context.state.view.non_album_tracks = [{ path: 'D:/Music/Loose.flac', title: 'Loose', duration_seconds: 60 }];

  context.openNonAlbumModal({ libraryWide: false });

  assert.match(header.innerHTML, /class="[^"]*\bnon-album-modal-back page-gallery-bar__back\b/);
});

// A library-wide Loose Tracks page whose table records the rows each section receives: those of the first paint
// (its innerHTML) and those appended to the section's body afterwards, in page order.
function openChunkedLooseTracksPage(context, tracks) {
  loadLooseTracksHeaderOwners(context);
  const overlay = new FakeElement('non-album-modal');
  const header = new FakeElement('non-album-modal-header');
  const table = new FakeElement('non-album-modal-table');
  overlay.addEventListener = () => {};
  overlay.querySelector = () => null;
  overlay.classList.toggle = () => {};
  const appended = new Map();
  const sections = new Map();
  const sectionIds = () => [...table.innerHTML.matchAll(/id="(loose-track-table-tracks-\d+)"/g)].map((match) => match[1]);
  const sectionHtml = (id) => {
    const start = table.innerHTML.indexOf(`id="${id}"`);
    const next = sectionIds().map((other) => table.innerHTML.indexOf(`id="${other}"`)).filter((at) => at > start);
    return table.innerHTML.slice(start, next.length ? Math.min(...next) : undefined) + (appended.get(id) || []).join('');
  };
  const pageHtml = () => sectionIds().map(sectionHtml).join('');
  const section = (id) => {
    if (!sections.has(id)) {
      const element = new FakeElement(id);
      const body = new FakeElement(`${id}-body`);
      body.insertAdjacentHTML = (position, html) => {
        assert.equal(position, 'beforeend');
        appended.set(id, [...(appended.get(id) || []), html]);
      };
      element.querySelector = (selector) => (selector === '.compact-data-table-body' ? body : null);
      sections.set(id, element);
    }
    return sections.get(id);
  };
  table.querySelector = (selector) => {
    const id = /^\[id="([^"]+)"\]$/.exec(selector)?.[1];
    if (id) return sectionIds().includes(id) ? section(id) : null;
    if (selector === '[data-track-search-match="true"]') {
      const id = sectionIds().find((candidate) => sectionHtml(candidate).includes('data-track-search-match="true"'));
      if (!id) return null;
      const match = new FakeElement('match');
      match.closest = (closest) => (closest === '.album-track-table__disc' ? section(id) : null);
      return match;
    }
    return null;
  };
  table.querySelectorAll = () => [];
  context.document.querySelectorAll = () => [];
  context.document.addEventListener = () => {};
  context.document.removeEventListener = () => {};
  context.document.body.appendChild(overlay);
  context.document.body.appendChild(header);
  context.document.body.appendChild(table);
  context.buildLooseTracksHeaderActionsHtml = () => '';
  context.syncAlbumTrackCreditMotion = () => {};
  context.attachSharedPlayer = () => {};
  context.URL = URL;
  context.state.view.library_non_album_tracks = tracks;
  context.state.view.library_non_album_tracks_hydrated_scope = context.getLibraryNonAlbumScopeKey();
  const rows = () => [...pageHtml().matchAll(/<div role="row" class="([^"]*album-track-table__row[^"]*)"[^>]*data-track-row-path="([^"]*)"[\s\S]*?album-track-table__number">([^<]*)</g)]
    .map(([, className, trackPath, number]) => ({ className, trackPath, number }));
  return { table, pageHtml, rows, section };
}

function looseTrackList(count, { match = -1 } = {}) {
  return Array.from({ length: count }, (_, index) => ({
    path: `D:/Music/Loose/${String(index).padStart(3, '0')}.flac`,
    title: index === match ? 'Needle song' : `Loose ${index}`,
    artist: 'Artist',
    duration_seconds: 60,
    // 150 Interviews, then 100 in Other: the first paint ends inside the Interviews section.
    exception_type: index < 150 ? 'Interview' : '',
  }));
}

async function flushLooseTracksFrames(flushAnimationFrame) {
  for (let frame = 0; frame < 20; frame += 1) {
    flushAnimationFrame();
    await new Promise((resolve) => setImmediate(resolve));
  }
}

test('a long Loose Tracks list paints its first rows, then adds the rest a chunk per frame in list order', async () => {
  const { context, flushAnimationFrame } = loadHelper();
  const tracks = looseTrackList(250);
  context.state.player.current = { path: tracks[120].path };
  const page = openChunkedLooseTracksPage(context, tracks);

  context.openNonAlbumModal({ libraryWide: true });

  assert.equal(page.rows().length, 100);
  // Counts and totals describe every row from the first paint.
  assert.match(page.table.innerHTML, /Interviews<\/span><span class="album-track-table__disc-count">150 tracks/);
  assert.match(page.table.innerHTML, /Other<\/span><span class="album-track-table__disc-count">100 tracks/);
  assert.match(page.table.innerHTML, /Total Length: 250:00/);

  await flushLooseTracksFrames(flushAnimationFrame);

  const rows = page.rows();
  assert.deepEqual(rows.map((row) => row.trackPath), tracks.map((track) => track.path));
  assert.deepEqual(rows.map((row) => row.number), tracks.map((_, index) => String(index + 1)));
  // A row added later shows the playback state of the moment it is added.
  assert.deepEqual(rows.filter((row) => row.className.includes('album-track-table__row--current')).map((row) => row.trackPath),
    [tracks[120].path]);
});

test('bounded interaction: each later Loose Tracks frame adds one chunk of rows, whatever the list length', async () => {
  const { createInteractionCounter, measureScalePair } = require('../helpers/bounded-interaction-counter');
  const laterFrame = async (trackCount) => {
    const { context, flushAnimationFrame } = loadHelper();
    const counter = createInteractionCounter();
    const page = openChunkedLooseTracksPage(context, looseTrackList(trackCount));
    context.fetch = async () => {
      counter.count('requests');
      return { ok: true, status: 200, json: async () => ({}) };
    };
    context.openNonAlbumModal({ libraryWide: true });
    flushAnimationFrame();
    flushAnimationFrame(); // the first rows settle and the first later chunk is scheduled
    flushAnimationFrame(); // the rest of the Interviews section
    const schedule = context.scheduleBrowserAnimationFrame;
    context.scheduleBrowserAnimationFrame = (callback) => {
      counter.count('animationFrames');
      return schedule(callback);
    };
    const before = page.rows().length;
    const counts = await counter.measure(() => {
      flushAnimationFrame(); // the first chunk of the long Other section
      counter.count('nodesCreated', page.rows().length - before);
    });
    assert.equal(page.rows().length, 250, 'the frame added a whole chunk after the 150 Interviews');
    return counts;
  };
  await measureScalePair({
    id: 'js:runtime/modal-and-overlay-helpers.js#appendLater',
    small: 250,
    large: 5000,
    run: laterFrame,
    budgets: { nodesCreated: 100, animationFrames: 1, requests: 0 },
    growth: { metric: 'nodesCreated', largeMinusSmallMax: 0 },
  });
});

// The library-wide list read a page at a time (owner, 2026-12-08): `total` stored loose tracks, the first
// `interviews` of them Interviews and the rest Other, served `pageRows` per page in list order. Each answer names
// the whole list's counts, and where the next page starts while more follow.
function openPagedLooseTracksPage(context, { total, interviews = Math.floor(total / 2), pageRows = 200 } = {}) {
  const page = openChunkedLooseTracksPage(context, []);
  delete context.state.view.library_non_album_tracks;
  delete context.state.view.library_non_album_tracks_hydrated_scope;
  context.state.view.visible_library_categories = ['main_library'];
  context.updateGalleryMainControls = () => {};
  context.rerenderOpenLibraryNonAlbumModal = () => {};
  const track = (index) => ({
    path: `D:/Music/Loose/${String(index).padStart(6, '0')}.flac`,
    title: `Loose ${index}`,
    artist: 'Artist',
    duration_seconds: 60,
    exception_type: index < interviews ? 'Interview' : '',
    is_problematic: false,
  });
  const totals = {
    track_count: total,
    duration_seconds: total * 60,
    sections: [
      { exception_type: 'Interview', custom_collection_name: '', track_count: interviews, duration_seconds: interviews * 60 },
      { exception_type: '', custom_collection_name: '', track_count: total - interviews, duration_seconds: (total - interviews) * 60 },
    ].filter((section) => section.track_count),
  };
  const requested = [];
  context.fetch = async (input) => {
    const url = new URL(String(input?.url ?? input), 'http://localhost');
    requested.push(url);
    const start = Number(url.searchParams.get('after') || 0);
    const end = Math.min(total, start + (Number(url.searchParams.get('page_size')) || pageRows));
    return {
      ok: true,
      status: 200,
      json: async () => ({
        library_non_album_tracks: Array.from({ length: end - start }, (_, offset) => track(start + offset)),
        loose_tracks_page: { after: end < total ? String(end) : null },
        loose_tracks_totals: totals,
      }),
    };
  };
  // Each section's last row, which the page-end observer watches.
  const lastRows = new Map();
  const querySelector = page.table.querySelector;
  page.table.querySelector = (selector) => {
    const id = /^\[id="([^"]+)"\] \.compact-data-table-body$/.exec(selector)?.[1];
    if (!id) return querySelector(selector);
    if (!lastRows.has(id)) lastRows.set(id, new FakeElement(`${id}-last-row`));
    return querySelector(`[id="${id}"]`) ? { lastElementChild: lastRows.get(id) } : null;
  };
  const observers = [];
  context.IntersectionObserver = class {
    constructor(callback, options) {
      this.callback = callback;
      this.options = options;
      this.observed = [];
      this.disconnected = false;
      observers.push(this);
    }

    observe(element) { this.observed.push(element); }

    disconnect() { this.disconnected = true; }
  };
  const watching = () => observers.filter((observer) => !observer.disconnected && observer.observed.length);
  // The last row comes within a screen of view.
  const scrollToEnd = () => watching().forEach((observer) => observer.callback(
    observer.observed.map((target) => ({ target, isIntersecting: true })), observer,
  ));
  return { ...page, requested, watching, scrollToEnd, track };
}

async function settleLooseTracksPage(flushAnimationFrame) {
  for (let turn = 0; turn < 4; turn += 1) {
    await new Promise((resolve) => setImmediate(resolve));
    await flushLooseTracksFrames(flushAnimationFrame);
  }
}

test('a paged Loose Tracks list draws every section and count from the whole list, then adds the next page at its end', async () => {
  const { context, flushAnimationFrame } = loadHelper();
  const page = openPagedLooseTracksPage(context, { total: 6, interviews: 4, pageRows: 3 });
  await context.hydrateLibraryNonAlbumTracks({ resolveLibrary: true });
  context.openNonAlbumModal({ libraryWide: true });
  await settleLooseTracksPage(flushAnimationFrame);

  assert.equal(page.requested.length, 1);
  assert.equal(page.requested[0].searchParams.has('after'), false);
  assert.deepEqual(page.rows().map((row) => row.number), ['1', '2', '3']);
  // The subtitle, every section, its count and the total length are the whole list's, before its rows are read.
  assert.match(context.document.getElementById('non-album-modal-header').innerHTML, /6 tracks/);
  assert.match(page.table.innerHTML, /Interviews<\/span><span class="album-track-table__disc-count">4 tracks/);
  assert.match(page.table.innerHTML, /Other<\/span><span class="album-track-table__disc-count">2 tracks/);
  assert.match(page.table.innerHTML, /Total Length: 6:00/);
  assert.equal(page.watching().length, 1, 'the last shown row is watched');
  assert.equal(page.watching()[0].options.rootMargin, '0px 0px 600px 0px');

  page.scrollToEnd();
  page.scrollToEnd();
  await settleLooseTracksPage(flushAnimationFrame);

  assert.deepEqual(page.requested.map((url) => url.searchParams.get('after')), [null, '3'], 'one read of the next page');
  const rows = page.rows();
  assert.deepEqual(rows.map((row) => row.trackPath), Array.from({ length: 6 }, (_, index) => page.track(index).path));
  assert.deepEqual(rows.map((row) => row.number), ['1', '2', '3', '4', '5', '6'], 'numbered after the rows before them');
  assert.equal(page.watching().length, 0, 'nothing is watched once every page is read');
  page.scrollToEnd();
  await context.loadNextLibraryLooseTracksPage();
  assert.equal(page.requested.length, 2, 'the end of the list asks nothing');
});

// Owner (2026-12-11): the 200-row pages stay, but the header always names the whole list's total, never the rows read.
test('the Loose Tracks header names the whole list while its pages load, after a redraw, and once every page is read', async () => {
  const { context, flushAnimationFrame } = loadHelper();
  const page = openPagedLooseTracksPage(context, { total: 7, interviews: 4, pageRows: 3 });
  const header = () => context.document.getElementById('non-album-modal-header').innerHTML;
  await context.hydrateLibraryNonAlbumTracks({ resolveLibrary: true });
  context.openNonAlbumModal({ libraryWide: true });
  await settleLooseTracksPage(flushAnimationFrame);
  assert.equal(page.rows().length, 3);
  assert.match(header(), /7 tracks/);

  page.scrollToEnd();
  await settleLooseTracksPage(flushAnimationFrame);
  assert.equal(page.rows().length, 6);
  context.refreshOpenLooseTracksPage();
  await settleLooseTracksPage(flushAnimationFrame);
  assert.match(header(), /7 tracks/, 'a redraw while pages follow keeps the total');
  assert.doesNotMatch(header(), /6 tracks/);

  page.scrollToEnd();
  await settleLooseTracksPage(flushAnimationFrame);
  assert.deepEqual(page.requested.map((url) => url.searchParams.get('after')), [null, '3', '6'], 'every page is read');
  assert.equal(context.libraryLooseTracksIncomplete(), false);
  context.refreshOpenLooseTracksPage();
  await settleLooseTracksPage(flushAnimationFrame);
  assert.match(header(), /7 tracks/);
});

// FTC-LOOSE-PERF-001P / FTC-LOOSE-PAGES-001: a reopened Loose Tracks page starts at its first row. Chrome keeps a
// hidden scroller's offset, so a page left scrolled down reopened inside its shorter first chunk (row 90 of 100).
test('a reopened Loose Tracks page starts at its first row; a redraw of the open page keeps its scroll', async () => {
  const { context, flushAnimationFrame } = loadHelper();
  const page = openPagedLooseTracksPage(context, { total: 7, interviews: 4, pageRows: 3 });
  const wrap = new FakeElement('non-album-modal-table-wrap');
  wrap.scrollTop = 0;
  page.table.closest = (selector) => (selector === '.non-album-modal-table-wrap' ? wrap : null);
  await context.hydrateLibraryNonAlbumTracks({ resolveLibrary: true });
  context.openNonAlbumModal({ libraryWide: true });
  await settleLooseTracksPage(flushAnimationFrame);
  page.scrollToEnd();
  await settleLooseTracksPage(flushAnimationFrame);
  wrap.scrollTop = 4000;

  context.refreshOpenLooseTracksPage();
  await settleLooseTracksPage(flushAnimationFrame);
  assert.equal(wrap.scrollTop, 4000, 'a redraw of the open page keeps where the user scrolled');

  context.closeNonAlbumModal();
  assert.equal(context.document.getElementById('non-album-modal').hidden, true);
  context.openNonAlbumModal({ libraryWide: true });
  assert.equal(wrap.scrollTop, 0, 'the reopened page shows its first row');
});

test('a Loose Tracks list the store still builds names the tallied count in its header, not the rows of its page', async () => {
  const { context, flushAnimationFrame } = loadHelper();
  const page = openPagedLooseTracksPage(context, { total: 3, interviews: 0, pageRows: 3 });
  const stored = 900;
  context.fetch = async () => ({ ok: true, status: 200, json: async () => ({
    library_non_album_tracks: [0, 1, 2].map(page.track),
    loose_tracks_page: { after: '3' },
    loose_tracks_totals: { track_count: stored, duration_seconds: stored * 60,
      sections: [{ exception_type: '', custom_collection_name: '', track_count: stored, duration_seconds: stored * 60 }] },
    non_album_tracks_partial: true,
  }) });
  context.scheduleDeferredNonAlbumRetry = () => {};
  await context.hydrateLibraryNonAlbumTracks({ resolveLibrary: true });
  context.openNonAlbumModal({ libraryWide: true });
  await settleLooseTracksPage(flushAnimationFrame);

  assert.match(context.document.getElementById('non-album-modal-header').innerHTML, /900 tracks/);
});

test('a collection opened while only some pages of the library-wide list are held reads its own collection', async () => {
  const { context, flushAnimationFrame } = loadHelper();
  const page = openPagedLooseTracksPage(context, { total: 7, interviews: 4, pageRows: 3 });
  await context.hydrateLibraryNonAlbumTracks({ resolveLibrary: true });
  context.openNonAlbumModal({ libraryWide: true });
  await settleLooseTracksPage(flushAnimationFrame);

  await context.hydrateDeferredNonAlbumTracks({ libraryWide: true, resolveLibrary: true, collectionName: 'Night' });

  assert.deepEqual(page.requested.map((url) => url.searchParams.get('collection')), [null, 'Night']);
});

test('request capture: scrolling to the end of the Loose Tracks list reads one next page', async () => {
  const id = 'js:runtime/modal-and-overlay-helpers.js#observeLooseTracksPageEnd';
  const { measureInteractionContract: measurePagedContract } = require('../helpers/request-capture');
  await measurePagedContract(id, {
    async setup(total) {
      const loaded = loadHelper();
      const page = openPagedLooseTracksPage(loaded.context, { total });
      await loaded.context.hydrateLibraryNonAlbumTracks({ resolveLibrary: true });
      loaded.context.openNonAlbumModal({ libraryWide: true });
      await settleLooseTracksPage(loaded.flushAnimationFrame);
      return { ...loaded, page };
    },
    async act({ flushAnimationFrame, page }) {
      const before = page.requested.length;
      const shown = page.rows().length;
      page.scrollToEnd();
      page.scrollToEnd();
      await settleLooseTracksPage(flushAnimationFrame);
      assert.equal(page.rows().length, shown + 200, 'the scroll added the next page of rows');
      return {
        requests: page.requested.slice(before).map((url) => `${url.pathname}${url.search}`),
        metrics: { rowsAdded: page.rows().length - shown },
      };
    },
  });
});

test('a search opening Loose Tracks reveals a match that only a later chunk adds', async () => {
  const { context, flushAnimationFrame } = loadHelper();
  const tracks = looseTrackList(250, { match: 240 });
  context.buildApiUrl = () => '/view-data?surface=albums&query=needle';
  context.state.view.query = 'needle';
  context.state.view.album_count = 0;
  context.state.view.artist_groups = [];
  context.state.ui.looseOnlySearchSubmittedQuery = 'needle';
  const page = openChunkedLooseTracksPage(context, tracks);
  const revealed = [];
  context.revealAlbumTrackTableDisc = (section) => revealed.push(section);

  const opened = context.openLooseTracksForLooseOnlySearch();

  assert.doesNotMatch(page.pageHtml(), /Needle song/);
  await flushLooseTracksFrames(flushAnimationFrame);
  await opened;

  assert.match(page.pageHtml(), /album-track-table__row--search-match[^"]*" data-cdt-row-key="D:\/Music\/Loose\/240\.flac"/);
  assert.deepEqual(revealed, [page.section('loose-track-table-tracks-2')]);
});

test('empty Loose Tracks does not offer Edit Tags', () => {
  const { context } = loadHelper();
  loadLooseTracksHeaderOwners(context);
  const overlay = new FakeElement('non-album-modal');
  const header = new FakeElement('non-album-modal-header');
  const table = new FakeElement('non-album-modal-table');
  overlay.addEventListener = () => {};
  overlay.querySelector = () => null;
  overlay.classList.toggle = () => {};
  context.document.querySelectorAll = () => [];
  context.document.addEventListener = () => {};
  context.document.removeEventListener = () => {};
  context.document.body.appendChild(overlay);
  context.document.body.appendChild(header);
  context.document.body.appendChild(table);
  context.state.view = { library_non_album_tracks: [] };
  context.state.ui = {};
  context.hasHydratedLibraryNonAlbumTracks = () => true;
  context.getVisibleNonAlbumTracks = () => [];
  context.buildLooseTracksHeaderActionsHtml = () => '<button data-open-non-album-tag-editor="1">Edit</button>';

  context.openNonAlbumModal({ libraryWide: true });

  assert.match(header.innerHTML, /Loose Tracks/);
  assert.doesNotMatch(header.innerHTML, /data-open-non-album-tag-editor/);
});

test('artist-scoped Loose Tracks places Back before the header title', () => {
  const { context } = loadHelper();
  const overlay = new FakeElement('non-album-modal');
  const header = new FakeElement('non-album-modal-header');
  const table = new FakeElement('non-album-modal-table');
  overlay.addEventListener = () => {};
  overlay.querySelector = () => null;
  overlay.classList.toggle = () => {};
  context.document.querySelectorAll = () => [];
  context.document.addEventListener = () => {};
  context.document.removeEventListener = () => {};
  context.document.body.appendChild(overlay);
  context.document.body.appendChild(header);
  context.document.body.appendChild(table);
  context.state.view = { selected_artist: 'Agalloch', non_album_tracks_deferred: false };
  context.state.ui = {};
  context.getVisibleNonAlbumTracks = () => [{ path: '/music/agalloch/loose.flac', title: 'Loose' }];
  loadLooseTracksHeaderOwners(context);
  context.buildLooseTracksHeaderActionsHtml = () => '';

  context.openNonAlbumModal({ libraryWide: false });

  assert.match(
    header.innerHTML,
    // The page header is the shared Gallery Bar with its page heading (eea310882).
    /data-close-non-album-modal="1"[^>]*aria-label="Back to Agalloch"[\s\S]*?<h1 class="gallery-bar__title"[^>]*>Loose Tracks<\/h1>/,
  );
});

test('initial artist loose tracks remain usable without a second gallery request', async () => {
  const { context } = loadHelper();
  const tracks = [{ path: '/music/agalloch/loose.flac', artist: 'Agalloch', title: 'Loose' }];
  context.state.view = { selected_artist: 'Agalloch', non_album_tracks: tracks, non_album_tracks_deferred: false };
  context.buildApiUrl = () => '/view-data?surface=albums&artist=Agalloch&include_non_album=1';
  context.URL = URL;
  context.fetch = () => { throw new Error('Initial artist payload must not trigger another gallery request'); };
  assert.deepEqual(await context.hydrateDeferredNonAlbumTracks(), tracks);
  assert.deepEqual(Array.from(context.getVisibleNonAlbumTracks()), tracks);
});

test('deferred non-album tracks hydrate without rerendering the gallery', async () => {
  const { context } = loadHelper();
  const requested = [];
  let controlSyncs = 0;
  context.updateGalleryMainControls = () => { controlSyncs += 1; };
  context.state.view = {
    selected_artist: 'Agalloch',
    non_album_tracks: [],
    non_album_tracks_deferred: true,
  };
  context.buildApiUrl = () => '/view-data?surface=albums&artist=Agalloch&omit_sidebar=1';
  context.URL = URL;
  context.fetch = async (url) => {
    requested.push(url);
    return {
      ok: true,
      status: 200,
      json: async () => ({
        selected_artist: 'Agalloch',
        non_album_tracks: [{ path: '/music/agalloch/loose.flac', title: 'Loose' }],
        non_album_tracks_deferred: false,
      }),
    };
  };

  await context.hydrateDeferredNonAlbumTracks();

  assert.equal(requested.length, 1);
  assert.equal(new URL(requested[0], 'http://localhost').pathname, '/library/loose-tracks');
  assert.equal(new URL(requested[0], 'http://localhost').searchParams.get('artist'), 'Agalloch');
  assert.equal(new URL(requested[0], 'http://localhost').searchParams.get('include_non_album'), null);
  assert.deepEqual(Array.from(context.state.view.non_album_tracks, track => track.title), ['Loose']);
  assert.equal(context.state.view.non_album_tracks_deferred, false);
  assert.equal(controlSyncs, 1);
});

test('artist loose-track availability automatically retries a deferred snapshot and follows inventory revision', async () => {
  const { context } = loadHelper();
  const requested = [];
  const timers = [];
  let controlSyncs = 0;
  const responses = [
    { non_album_track_count: 0, non_album_tracks_deferred: true },
    { non_album_track_count: 2 },
  ];
  context.URL = URL;
  context.updateGalleryMainControls = () => { controlSyncs += 1; };
  context.scheduleBrowserTimeout = (callback, delay) => {
    timers.push({ callback, delay });
    return timers.length;
  };
  context.state.status = { inventory_mutation_revision: 7 };
  context.state.view = {
    selected_artist: 'Agalloch',
    visible_library_categories: ['main_library'],
    non_album_tracks: [],
    non_album_tracks_deferred: true,
  };
  context.fetch = async (url) => {
    requested.push(String(url));
    return { ok: true, status: 200, json: async () => responses.shift() };
  };

  assert.equal(await context.hydrateArtistNonAlbumAvailability(), 0);
  assert.equal(context.hasHydratedArtistNonAlbumAvailability(), false);
  assert.equal(requested.length, 1);
  assert.equal(timers.length, 1);
  assert.ok(timers[0].delay > 0);
  await timers[0].callback();
  assert.equal(requested.length, 2);
  assert.equal(context.state.view.non_album_track_count, 2);
  assert.equal(controlSyncs, 1);

  const url = new URL(requested[0], 'http://localhost');
  assert.equal(url.pathname, '/library/loose-tracks');
  assert.equal(url.searchParams.get('artist'), 'Agalloch');
  assert.equal(url.searchParams.get('availability'), '1');
  assert.equal(url.searchParams.get('inventory_revision'), '7');
  assert.equal(context.state.view.non_album_tracks_deferred, true);
  assert.equal(context.hasHydratedArtistNonAlbumAvailability(), true);
  context.state.status.inventory_mutation_revision = 8;
  assert.equal(context.hasHydratedArtistNonAlbumAvailability(), false);
});

test('artist loose-track availability ignores gallery search and expands a matched subset to the full artist collection', async () => {
  const { context } = loadHelper();
  const requested = [];
  context.URL = URL;
  context.updateGalleryMainControls = () => {};
  context.state.view = {
    selected_artist: 'ДДТ',
    query: 'ремиксы',
    visible_library_categories: ['main_library'],
    non_album_tracks: [{ path: '/music/ddt/remix.flac', artist: 'ДДТ', title: 'Ремиксы' }],
    non_album_tracks_deferred: false,
  };
  context.fetch = async (url) => {
    const requestUrl = new URL(url, 'http://localhost');
    requested.push(requestUrl);
    return {
      ok: true,
      status: 200,
      json: async () => requestUrl.searchParams.get('availability') === '1'
        ? { non_album_track_count: 2 }
        : {
          non_album_tracks: [
            { path: '/music/ddt/remix.flac', artist: 'ДДТ', title: 'Ремиксы' },
            { path: '/music/ddt/other.flac', artist: 'ДДТ', title: 'Другая песня' },
          ],
        },
    };
  };

  assert.equal(await context.hydrateArtistNonAlbumAvailability(), 2);
  assert.equal(requested.length, 1);
  assert.equal(requested[0].pathname, '/library/loose-tracks');
  assert.equal(requested[0].searchParams.get('artist'), 'ДДТ');
  assert.equal(requested[0].searchParams.get('availability'), '1');
  assert.equal(requested[0].searchParams.get('q'), null);
  assert.equal(context.state.view.non_album_tracks_deferred, true,
    'a search-matched subset must not masquerade as the full artist collection');

  await context.hydrateDeferredNonAlbumTracks();
  assert.equal(requested.length, 2);
  assert.equal(requested[1].pathname, '/library/loose-tracks');
  assert.equal(requested[1].searchParams.get('artist'), 'ДДТ');
  assert.equal(requested[1].searchParams.get('q'), null);
  assert.deepEqual(Array.from(context.state.view.non_album_tracks, track => track.title), ['Ремиксы', 'Другая песня']);
});

test('confirmed zero artist loose-track availability remains terminal under search', async () => {
  const { context } = loadHelper();
  const requested = [];
  context.URL = URL;
  context.updateGalleryMainControls = () => {};
  context.state.view = {
    selected_artist: 'Начало Века',
    query: 'ремиксы',
    non_album_tracks: [],
    non_album_tracks_deferred: true,
  };
  context.fetch = async (url) => {
    requested.push(new URL(url, 'http://localhost'));
    return { ok: true, status: 200, json: async () => ({ non_album_track_count: 0 }) };
  };

  assert.equal(await context.hydrateArtistNonAlbumAvailability(), 0);
  assert.equal(context.hasHydratedArtistNonAlbumAvailability(), true);
  assert.equal(requested[0].searchParams.get('artist'), 'Начало Века');
  assert.equal(requested[0].searchParams.get('q'), null);
});

test('an availability asked before the inventory revision is known answers for the revision it names (FTC-NON-ALBUM-012)', async () => {
  const { context } = loadHelper();
  const requested = [];
  context.URL = URL;
  context.updateGalleryMainControls = () => {};
  context.state.status = {};
  context.state.view = {
    selected_artist: 'E2E Rarity Artist', query: '', visible_library_categories: ['main_library'],
    non_album_tracks: [], non_album_tracks_deferred: true,
  };
  context.fetch = async (url) => {
    requested.push(new URL(url, 'http://localhost'));
    return { ok: true, status: 200, json: async () => ({ non_album_track_count: 1, inventory_mutation_revision: 0 }) };
  };

  assert.equal(await context.hydrateArtistNonAlbumAvailability(), 1);
  assert.equal(requested[0].searchParams.has('inventory_revision'), false);
  assert.equal(context.hasHydratedArtistNonAlbumAvailability(), true, 'still answered before the revision is known');
  context.state.status = { inventory_mutation_revision: 0 };
  assert.equal(context.hasHydratedArtistNonAlbumAvailability(), true, 'the answer was for revision 0');
  assert.equal(await context.hydrateArtistNonAlbumAvailability(), 1);
  assert.equal(requested.length, 1, 'one ask for the artist, not a second once the revision arrives');
  context.state.status = { inventory_mutation_revision: 1 };
  assert.equal(context.hasHydratedArtistNonAlbumAvailability(), false, 'a newer revision asks again');
});

test('a search whose answer found no loose track sends no Loose Tracks search read', async () => {
  const { context } = loadHelper();
  const requested = [];
  context.URL = URL;
  context.updateGalleryMainControls = () => {};
  context.buildApiUrl = (current) => `/view-data?q=${encodeURIComponent(current.query || '')}`;
  context.state.status = { inventory_mutation_revision: 7 };
  context.state.view = {
    query: 'stream of poassion', visible_library_categories: ['main_library'], library_non_album_search_match: false,
  };
  context.fetch = async (url) => {
    requested.push(String(url));
    return { ok: true, status: 200, json: async () => ({ library_non_album_tracks: [] }) };
  };

  assert.equal((await context.hydrateLibraryNonAlbumTracks()).length, 0);
  assert.deepEqual(requested, [], 'the search answer already settled it');
  assert.equal(context.hasNonAlbumSearchMatches({ libraryWide: true }), false);
});

test('library loose tracks automatically retry a deferred snapshot and follow the Loose Tracks revision', async () => {
  const { context } = loadHelper();
  const requested = [];
  const timers = [];
  const responses = [
    { library_non_album_tracks: [], non_album_tracks_deferred: true },
    { library_non_album_tracks: [{ path: '/music/loose.flac', title: 'Loose' }] },
  ];
  context.URL = URL;
  context.updateGalleryMainControls = () => {};
  context.scheduleBrowserTimeout = (callback, delay) => {
    timers.push({ callback, delay });
    return timers.length;
  };
  context.state.status = { inventory_mutation_revision: 7, loose_tracks_revision: '5.7' };
  context.state.view = { visible_library_categories: ['main_library'] };
  context.fetch = async (url) => {
    requested.push(String(url));
    return { ok: true, status: 200, json: async () => responses.shift() };
  };

  assert.deepEqual(await context.hydrateLibraryNonAlbumTracks(), []);
  assert.equal(context.hasHydratedLibraryNonAlbumTracks(), false);
  assert.equal(requested.length, 1);
  assert.equal(timers.length, 1);
  await timers[0].callback();
  assert.equal(context.state.view.library_non_album_tracks[0].title, 'Loose');
  const asked = new URL(requested[0], 'http://localhost').searchParams;
  assert.equal(asked.get('loose_revision'), '5.7');
  assert.equal(asked.has('inventory_revision'), false, 'the inventory revision is no part of the Loose Tracks scope');
  assert.equal(context.hasHydratedLibraryNonAlbumTracks(), true);
  context.state.status.inventory_mutation_revision = 8;
  assert.equal(context.hasHydratedLibraryNonAlbumTracks(), true, 'album-only work leaves the list current');
  context.state.status.loose_tracks_revision = '5.8';
  assert.equal(context.hasHydratedLibraryNonAlbumTracks(), false);
});

function openLibraryLooseTracksPage({ collection = '' } = {}) {
  const { context } = loadHelper();
  const requested = [];
  context.URL = URL;
  context.updateGalleryMainControls = () => {};
  context.getNonAlbumModalElements = () => ({ overlay: { hidden: false } });
  context.rerenderOpenLibraryNonAlbumModal = () => {};
  context.state.ui.nonAlbumLibraryWide = true;
  context.state.ui.nonAlbumCollectionName = collection;
  context.state.status = { inventory_mutation_revision: 7, loose_tracks_revision: '5.7' };
  context.state.view = { visible_library_categories: ['main_library'] };
  context.fetch = async (url) => {
    requested.push(new URL(url, 'http://localhost'));
    return { ok: true, status: 200, json: async () => ({ library_non_album_tracks: [
      { path: '/music/one.flac', title: 'One', exception_type: 'Custom Collection', custom_collection_name: 'Night' }] }) };
  };
  return { context, requested };
}

test('an open library-wide Loose Tracks page asks again only when its list changes (a file deleted on disk)', async () => {
  const { context, requested } = openLibraryLooseTracksPage();
  await context.hydrateLibraryNonAlbumTracks({ resolveLibrary: true });
  assert.equal(requested.length, 1);

  context.syncOpenLooseTracksToInventory();
  assert.equal(requested.length, 1, 'the same list asks nothing');
  context.state.status.loose_tracks_revision = '5.8';
  context.syncOpenLooseTracksToInventory();
  context.syncOpenLooseTracksToInventory();
  await new Promise((resolve) => setImmediate(resolve));

  assert.equal(requested.length, 2);
  assert.equal(requested[1].searchParams.get('loose_revision'), '5.8');
  assert.equal(context.hasHydratedLibraryNonAlbumTracks(), true);
});

// Owner 2026-12-07 (Sandbox1): background cover lookups moved the inventory revision three times in 20 s while a
// collection was open, and each move read the whole Loose Tracks list again (809 KB, 1.1-1.5 s each).
for (const collection of ['', 'Night']) {
  test(`request capture: an open ${collection ? 'collection' : 'Loose Tracks page'} sends no request while only the inventory revision moves`, async () => {
    const { context, requested } = openLibraryLooseTracksPage({ collection });
    await context.hydrateDeferredNonAlbumTracks({ libraryWide: true, resolveLibrary: true, collectionName: collection });
    const opened = requested.length;
    for (let revision = 8; revision < 108; revision += 1) {
      context.state.status = { ...context.state.status, inventory_mutation_revision: revision };
      context.syncOpenLooseTracksToInventory();
    }
    await new Promise((resolve) => setImmediate(resolve));
    assert.equal(opened, 1);
    assert.equal(requested.length, opened, '100 album-only revisions sent no Loose Tracks request');
  });
}

test('request capture: opening a collection reads only that collection, by its key', async () => {
  const { context, requested } = openLibraryLooseTracksPage({ collection: 'Night' });
  const tracks = await context.hydrateDeferredNonAlbumTracks({ libraryWide: true, resolveLibrary: true, collectionName: 'Night' });
  await context.hydrateDeferredNonAlbumTracks({ libraryWide: true, resolveLibrary: true, collectionName: 'Night' });

  assert.deepEqual(requested.map((url) => [url.pathname, url.searchParams.get('collection'), url.searchParams.get('loose_revision')]),
    [['/library/loose-tracks', 'Night', '5.7']], 'one scoped read, and none again for the same collection');
  assert.deepEqual(Array.from(tracks, (track) => track.title), ['One']);
  assert.deepEqual(context.getVisibleNonAlbumTracks({ libraryWide: true, collectionName: 'Night' }).map((track) => track.title), ['One']);
  assert.equal(context.hasHydratedLibraryNonAlbumTracks(), false, 'the library-wide list was never read');

  // Its list changed: only the open collection is asked again.
  context.state.status.loose_tracks_revision = '5.8';
  context.syncOpenLooseTracksToInventory();
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(requested.map((url) => [url.searchParams.get('collection'), url.searchParams.get('loose_revision')]),
    [['Night', '5.7'], ['Night', '5.8']]);
});

test('a collection opened while the library-wide list is held reads nothing', async () => {
  const { context, requested } = openLibraryLooseTracksPage();
  await context.hydrateLibraryNonAlbumTracks({ resolveLibrary: true });
  await context.hydrateDeferredNonAlbumTracks({ libraryWide: true, resolveLibrary: true, collectionName: 'Night' });
  assert.equal(requested.length, 1);
  assert.equal(requested[0].searchParams.has('collection'), false);
  assert.deepEqual(context.getVisibleNonAlbumTracks({ libraryWide: true, collectionName: 'Night' }).map((track) => track.title), ['One']);
});

test('an answer that names the list after its drain stays current when the status poll names either revision', async () => {
  const { context, requested } = openLibraryLooseTracksPage();
  context.state.status.loose_tracks_revision = '5.7.w';
  context.fetch = async (url) => {
    requested.push(new URL(url, 'http://localhost'));
    return { ok: true, status: 200, json: async () => ({ library_non_album_tracks: [], loose_tracks_revision: '5.9' }) };
  };
  await context.hydrateLibraryNonAlbumTracks({ resolveLibrary: true });
  context.syncOpenLooseTracksToInventory();
  context.state.status.loose_tracks_revision = '5.9';
  context.syncOpenLooseTracksToInventory();
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(requested.length, 1, 'the drained answer is not read again');
});

test('deferred non-album hydration accepts an equivalent reordered category scope', async () => {
  const { context } = loadHelper();
  let resolveRequest;
  context.updateGalleryMainControls = () => {};
  context.URL = URL;
  context.buildApiUrl = (view) => {
    const params = new URLSearchParams({
      surface: 'albums',
      artist: view.selected_artist || '',
    });
    for (const category of view.visible_library_categories || []) {
      params.append('category', category);
    }
    return `/view-data?${params}`;
  };
  context.fetch = async () => new Promise((resolve) => {
    resolveRequest = () => resolve({
      ok: true,
      status: 200,
      json: async () => ({
        selected_artist: 'Neal Morse',
        non_album_tracks: [{ path: '/music/neal-morse/loose.flac', title: 'Loose' }],
        non_album_tracks_deferred: false,
      }),
    });
  });
  context.state.view = {
    selected_artist: 'Neal Morse',
    visible_library_categories: ['main_library', 'new_arrivals', 'hoard'],
    non_album_tracks: [],
    non_album_tracks_deferred: true,
  };

  const hydration = context.hydrateDeferredNonAlbumTracks();
  await Promise.resolve();
  context.state.view.visible_library_categories = ['hoard', 'main_library', 'new_arrivals'];
  resolveRequest();
  await hydration;

  assert.deepEqual(
    Array.from(context.state.view.non_album_tracks, (track) => track.title),
    ['Loose'],
  );
  assert.equal(context.state.view.non_album_tracks_deferred, false);
});

test('loose-track search indicator follows confirmed custom-collection results and query scope', async () => {
  const { context } = loadHelper();
  context.URL = URL;
  context.updateGalleryMainControls = () => {};
  context.buildApiUrl = view => `/view-data?q=${encodeURIComponent(view.query || '')}`;
  context.state.view = { query: 'Bright Eyes', non_album_tracks_deferred: true };
  context.fetch = async () => ({ ok: true, json: async () => ({
    non_album_tracks: [],
    library_non_album_tracks: [{ title: 'At the Bottom of Everything', artist: 'Bright Eyes', exception_type: 'Custom Collection' }],
  }) });
  assert.equal(context.hasNonAlbumSearchMatches({ libraryWide: true }), false);
  assert.equal(context.hasHydratedLibraryNonAlbumTracks(), false);
  await context.hydrateDeferredNonAlbumTracks({ libraryWide: true });
  assert.equal(context.hasHydratedLibraryNonAlbumTracks(), true);
  assert.equal(context.hasNonAlbumSearchMatches({ libraryWide: true }), true);
  context.state.view.query = 'Another artist';
  assert.equal(context.hasHydratedLibraryNonAlbumTracks(), false);
  assert.equal(context.hasNonAlbumSearchMatches({ libraryWide: true }), false);
  context.state.view.query = '';
  assert.equal(context.hasNonAlbumSearchMatches({ libraryWide: true }), false);
});

test('decision A: the search answer drives the loose-track dot until the Loose Tracks read answers', async () => {
  const { context } = loadHelper();
  context.URL = URL;
  context.updateGalleryMainControls = () => {};
  context.buildApiUrl = view => `/view-data?q=${encodeURIComponent(view.query || '')}`;
  context.state.view = { query: 'Rarity', library_non_album_search_match: true };
  assert.equal(context.hasHydratedLibraryNonAlbumTracks(), false);
  assert.equal(context.hasNonAlbumSearchMatches({ libraryWide: true }), true, 'the dot shows with the first results frame');
  context.state.view.library_non_album_search_match = null;
  assert.equal(context.hasNonAlbumSearchMatches({ libraryWide: true }), false, 'an unknown answer waits for the read');
  context.state.view.library_non_album_search_match = true;
  context.fetch = async () => ({ ok: true, json: async () => ({ non_album_tracks: [], library_non_album_tracks: [] }) });
  await context.hydrateDeferredNonAlbumTracks({ libraryWide: true });
  assert.equal(context.hasNonAlbumSearchMatches({ libraryWide: true }), false, 'the hydrated read decides');
  context.state.view.query = '';
  assert.equal(context.hasNonAlbumSearchMatches({ libraryWide: true }), false);
});

test('library-wide non-album tracks hydrate after artist hydration completes', async () => {
  const { context } = loadHelper();
  const requested = [];
  context.updateGalleryMainControls = () => {};
  context.URL = URL;
  context.buildApiUrl = (view) => `/view-data?surface=albums&artist=${encodeURIComponent(view.selected_artist || '')}`;
  context.fetch = async (url) => {
    requested.push(String(url));
    const requestUrl = new URL(url, 'http://localhost');
    const libraryWide = requestUrl.pathname === '/library/loose-tracks'
      && !requestUrl.searchParams.has('artist');
    return {
      ok: true,
      status: 200,
      json: async () => ({
        non_album_tracks: [{ path: '/music/artist/loose.flac', title: 'Artist Loose' }],
        ...(libraryWide ? {
          library_non_album_tracks: [{ path: '/music/other/loose.flac', title: 'Library Loose' }],
        } : {}),
      }),
    };
  };
  context.state.view = {
    selected_artist: 'Neal Morse',
    non_album_tracks: [],
    library_non_album_tracks: [],
    non_album_tracks_deferred: true,
  };

  await context.hydrateDeferredNonAlbumTracks();
  await context.hydrateDeferredNonAlbumTracks({ libraryWide: true });
  await context.hydrateDeferredNonAlbumTracks({ libraryWide: true });

  assert.equal(requested.length, 2);
  assert.deepEqual(
    Array.from(context.state.view.library_non_album_tracks, (track) => track.title),
    ['Library Loose'],
  );

  context.state.view = {
    ...context.state.view,
    selected_artist: 'The Other Artist',
    non_album_tracks: [],
    library_non_album_tracks: [],
    non_album_tracks_deferred: true,
  };
  await context.hydrateDeferredNonAlbumTracks();
  await context.hydrateDeferredNonAlbumTracks({ libraryWide: true });
  assert.equal(requested.length, 3, 'another artist reuses the same library-wide Loose Tracks');
  // Library-wide Loose Tracks is its own request, never scoped to the selected artist.
  assert.equal(new URL(requested[1], 'http://localhost').pathname, '/library/loose-tracks');
  assert.equal(new URL(requested[1], 'http://localhost').searchParams.get('artist'), null);
});

test('current artist hydration reaches terminal state while library-wide hydration is pending', async () => {
  const { context } = loadHelper();
  let resolveArtistRequest;
  let resolveLibraryRequest;
  context.updateGalleryMainControls = () => {};
  context.URL = URL;
  context.buildApiUrl = (view) => `/view-data?surface=albums&artist=${encodeURIComponent(view.selected_artist || '')}`;
  context.fetch = async (url) => new Promise((resolve) => {
    const requestUrl = new URL(url, 'http://localhost');
    const libraryWide = requestUrl.pathname === '/library/loose-tracks'
      && !requestUrl.searchParams.has('artist');
    const respond = () => resolve({
      ok: true,
      status: 200,
      json: async () => ({
        selected_artist: 'Neal Morse',
        non_album_tracks: [],
        ...(libraryWide ? {
          library_non_album_tracks: [{ path: '/music/other/loose.flac', title: 'Library Loose' }],
        } : {}),
      }),
    });
    if (libraryWide) resolveLibraryRequest = respond;
    else resolveArtistRequest = respond;
  });
  context.state.view = {
    selected_artist: 'Neal Morse',
    non_album_tracks: [],
    non_album_tracks_deferred: true,
  };

  const artistHydration = context.hydrateDeferredNonAlbumTracks();
  await Promise.resolve();
  const libraryHydration = context.hydrateDeferredNonAlbumTracks({ libraryWide: true });
  await Promise.resolve();
  resolveArtistRequest();
  await artistHydration;

  assert.equal(context.state.view.non_album_tracks_deferred, false);
  assert.deepEqual(Array.from(context.state.view.non_album_tracks), []);

  resolveLibraryRequest();
  await libraryHydration;
  assert.deepEqual(
    Array.from(context.state.view.library_non_album_tracks, (track) => track.title),
    ['Library Loose'],
  );
});

test('late artist hydration preserves completed library-wide non-album tracks', async () => {
  const { context } = loadHelper();
  let resolveArtistRequest;
  let resolveLibraryRequest;
  context.updateGalleryMainControls = () => {};
  context.URL = URL;
  context.buildApiUrl = (view) => `/view-data?surface=albums&artist=${encodeURIComponent(view.selected_artist || '')}`;
  context.fetch = async (url) => new Promise((resolve) => {
    const requestUrl = new URL(url, 'http://localhost');
    const libraryWide = requestUrl.pathname === '/library/loose-tracks'
      && !requestUrl.searchParams.has('artist');
    const respond = () => resolve({
      ok: true,
      status: 200,
      json: async () => ({
        selected_artist: 'Neal Morse',
        non_album_tracks: [],
        ...(libraryWide ? {
          library_non_album_tracks: [{ path: '/music/other/loose.flac', title: 'Library Loose' }],
        } : {}),
      }),
    });
    if (libraryWide) resolveLibraryRequest = respond;
    else resolveArtistRequest = respond;
  });
  context.state.view = {
    selected_artist: 'Neal Morse',
    non_album_tracks: [],
    non_album_tracks_deferred: true,
  };

  const artistHydration = context.hydrateDeferredNonAlbumTracks();
  await Promise.resolve();
  const libraryHydration = context.hydrateDeferredNonAlbumTracks({ libraryWide: true });
  await Promise.resolve();
  resolveLibraryRequest();
  await libraryHydration;
  resolveArtistRequest();
  await artistHydration;

  assert.deepEqual(
    Array.from(context.state.view.library_non_album_tracks, (track) => track.title),
    ['Library Loose'],
  );
});

test('deferred non-album hydration starts a new request after gallery identity changes', async () => {
  const { context } = loadHelper();
  const requested = [];
  let resolveRootRequest;
  context.updateGalleryMainControls = () => {};
  context.URL = URL;
  context.buildApiUrl = (view) => `/view-data?surface=albums&artist=${encodeURIComponent(view.selected_artist || '')}`;
  context.fetch = async (url) => {
    requested.push(url);
    if (requested.length === 1) {
      return new Promise((resolve) => {
        resolveRootRequest = () => resolve({
          ok: true,
          status: 200,
          json: async () => ({ non_album_tracks: [] }),
        });
      });
    }
    return {
      ok: true,
      status: 200,
      json: async () => ({
        selected_artist: 'Neal Morse',
        non_album_tracks: [{ path: '/music/neal-morse/loose.flac', title: 'Loose Track' }],
      }),
    };
  };

  context.state.view = {
    selected_artist: '',
    non_album_tracks: [],
    non_album_tracks_deferred: true,
  };
  const rootHydration = context.hydrateDeferredNonAlbumTracks();
  await Promise.resolve();

  context.state.view = {
    selected_artist: 'Neal Morse',
    non_album_tracks: [],
    non_album_tracks_deferred: true,
  };
  const artistHydration = context.hydrateDeferredNonAlbumTracks();
  await Promise.resolve();

  assert.equal(requested.length, 2);
  resolveRootRequest();
  await Promise.all([rootHydration, artistHydration]);
  assert.deepEqual(
    Array.from(context.state.view.non_album_tracks, (track) => track.title),
    ['Loose Track'],
  );
  assert.equal(context.state.view.non_album_tracks_deferred, false);
});

test('artist deferred hydration is shared across query changes because it loads the full artist collection', async () => {
  const { context } = loadHelper();
  const requested = [];
  let resolveRequest;
  context.updateGalleryMainControls = () => {};
  context.URL = URL;
  context.fetch = async (url) => new Promise((resolve) => {
    requested.push(new URL(url, 'http://localhost'));
    resolveRequest = () => resolve({
      ok: true,
      status: 200,
      json: async () => ({
        non_album_tracks: [{ path: '/music/neal-morse/full.flac', title: 'Full Artist Scope' }],
      }),
    });
  });

  context.state.view = {
    selected_artist: 'Neal Morse',
    query: 'old',
    non_album_tracks: [],
    non_album_tracks_deferred: true,
  };
  const oldQueryHydration = context.hydrateDeferredNonAlbumTracks();
  await Promise.resolve();

  context.state.view = {
    selected_artist: 'Neal Morse',
    query: 'new',
    non_album_tracks: [],
    non_album_tracks_deferred: true,
  };
  const newQueryHydration = context.hydrateDeferredNonAlbumTracks();
  assert.equal(requested.length, 1);
  assert.equal(requested[0].pathname, '/library/loose-tracks');
  assert.equal(requested[0].searchParams.get('artist'), 'Neal Morse');
  assert.equal(requested[0].searchParams.get('q'), null);
  resolveRequest();
  await Promise.all([oldQueryHydration, newQueryHydration]);

  assert.deepEqual(
    Array.from(context.state.view.non_album_tracks, (track) => track.title),
    ['Full Artist Scope'],
  );
  assert.equal(context.state.view.non_album_tracks_deferred, false);
});

test('hiding a loaded source scopes Loose Tracks and its Edit tags collection', async () => {
  const { context } = loadHelper();
  for (const filename of ['gallery-album-types.js', 'gallery-main-state.js', 'gallery-main-interactions.js']) {
    vm.runInContext(fs.readFileSync(path.join(path.dirname(helperPath), filename), 'utf8'), context, { filename });
  }
  // These are the current public non-album payload shape: no root/category field.
  const mainTrack = { path: '/fixture/main/song.mp3', artist: 'Main Artist', title: 'Main loose song' };
  const hoardTrack = { path: '/fixture/hoard/song.mp3', artist: 'Hoard Artist', title: 'Hoard loose song' };
  const categories = ['main_library', 'new_arrivals', 'hoard'];
  context.state.view = {
    selected_artist: '', gallery_scope: 'all', query: '',
    visible_library_categories: categories, loaded_library_categories: categories,
    non_album_tracks: [mainTrack, hoardTrack],
  };
  const sourceTotalKeys = [
    '', 'hoard', 'hoard|main_library', 'hoard|main_library|new_arrivals',
    'hoard|new_arrivals', 'main_library', 'main_library|new_arrivals', 'new_arrivals',
  ];
  let completeSourceTotals;
  const sourceTotalsReady = new Promise(resolve => { completeSourceTotals = resolve; });
  context.fetch = async () => {
    await sourceTotalsReady;
    return {
      ok: true,
      json: async () => ({
        inventory_mutation_revision: 0,
        source_totals_by_scope: Object.fromEntries(sourceTotalKeys.map(key => [key, {
          artist_count: 1,
          album_count: 1,
        }])),
      }),
    };
  };
  context.window = { location: { href: 'http://localhost/' }, history: {} };
  context.renderArtistGroups = () => {};
  context.updateGalleryMainChrome = () => {};
  const requests = [];
  let completeRefresh;
  const responseReady = new Promise(resolve => { completeRefresh = resolve; });
  context.buildApiUrl = view => '/view?' + new URLSearchParams(
    view.visible_library_categories.map(category => ['category', category]),
  ).toString();
  context.fetchAndRender = async url => {
    requests.push(url);
    await responseReady;
    // Network boundary: the server already returns a category-scoped list.
    const selected = new URL(url, 'http://localhost').searchParams.getAll('category');
    if (!selected.includes('hoard')) context.state.view = {
      ...context.state.view, non_album_tracks: [mainTrack],
      visible_library_categories: selected, loaded_library_categories: selected,
    };
  };
  const edited = [];
  context.closeNonAlbumModal = () => {};
  context.openTagEditor = album => edited.push(album);
  context.showRepairAlert = () => {};

  const transition = context.transitionGalleryMain({ type: 'toggle-source', source: 'hoard' });
  assert.equal(context.getVisibleNonAlbumTracks().length, 0, 'unscoped records stay unavailable during refresh');
  context.openNonAlbumTagEditor();
  assert.equal(edited.length, 0, 'an immediate Edit tags action cannot use stale records');
  completeSourceTotals();
  await transition;
  completeRefresh();
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(Array.from(context.getVisibleNonAlbumTracks(), track => track.path), [mainTrack.path],
    'a hidden source must not remain in the Loose Tracks collection');
  context.openNonAlbumTagEditor();
  assert.deepEqual(Array.from(edited[0].tracks, track => track.path), [mainTrack.path]);
  assert.ok(requests.length > 0, 'payloads without category provenance need an authoritative scoped refresh');
});

test('backend-scoped non-album search matches survive an empty album gallery', () => {
  const { context } = loadHelper();
  const tracks = [
    { artist: 'Flying Colors', title: 'Family track' },
    { artist: 'Folkstone', title: 'Unrelated track' },
  ];
  context.state.view = { non_album_tracks: tracks, artist_groups: [{ artist: 'Neal Morse' }] };
  assert.deepEqual(Array.from(context.getVisibleNonAlbumTracks()), tracks);
  context.state.view.query = 'Family';
  context.state.view.non_album_tracks = [tracks[0]];
  context.state.view.artist_groups.push({ artist: 'Flying Colors' });
  assert.deepEqual(Array.from(context.getVisibleNonAlbumTracks()), [tracks[0]]);
  context.state.view.artist_groups = [];
  assert.deepEqual(Array.from(context.getVisibleNonAlbumTracks()), [tracks[0]]);
  context.state.view.selected_artist = 'Unrelated Artist';
  assert.equal(context.getVisibleNonAlbumTracks().length, 0);
});

test('non-album artist scope retains folder matches and canonical album artists', () => {
  const { context } = loadHelper();
  const tracks = [
    { artist: 'Unknown', display_path: 'Rock\\Neal Morse\\song.mp3' },
    { artist: 'Guest', album_artist: 'neal morse' },
    { artist: 'Other', display_path: 'Rock\\Other\\Neal Morse.mp3' },
  ];
  context.state.view = { selected_artist: 'Neal Morse', non_album_tracks: tracks };
  assert.deepEqual(Array.from(context.getVisibleNonAlbumTracks()), tracks.slice(0, 2));
});

test('library-wide Loose Tracks bypasses selected artist while artist menu retains its scope', () => {
  const { context } = loadHelper();
  const tracks = [
    { path: 'C:/Music/A/a.mp3', artist: 'A', exception_type: 'Custom Collection' },
    { path: 'C:/Music/B/b.mp3', artist: 'B', exception_type: 'Random songs' },
  ];
 context.state.view = {
   selected_artist: 'A',
   non_album_tracks: [tracks[0]],
   library_non_album_tracks: tracks,
 };
  context.URL = URL;
  context.buildApiUrl = (view) => `/view-data?artist=${encodeURIComponent(view.selected_artist || '')}`;
  assert.deepEqual(Array.from(context.getVisibleNonAlbumTracks()), [tracks[0]]);
  assert.deepEqual(Array.from(context.getVisibleNonAlbumTracks({ libraryWide: true })), [],
    'unhydrated library-wide data is pending, not a confirmed empty library');
  context.state.view.library_non_album_tracks_hydrated_scope = context.getLibraryNonAlbumScopeKey();
  assert.deepEqual(Array.from(context.getVisibleNonAlbumTracks({ libraryWide: true })), tracks);
  context.state.view.selected_artist = 'B';
  assert.equal(context.hasHydratedLibraryNonAlbumTracks(), true, 'changing artist keeps the library scope');
  assert.deepEqual(Array.from(context.getVisibleNonAlbumTracks({ libraryWide: true })), tracks);  tracks[0].custom_collection_name = 'Night';
  assert.deepEqual(Array.from(context.getVisibleNonAlbumTracks({
    libraryWide: true,
    collectionName: 'Night',
  })), [tracks[0]]);
});

test('a loose-only search match redraws the searching loader after Loose Tracks opens over it', async () => {
  // FTC-LOOSE-SEARCH-001: the loader kept "Searching" forever once a search's loose tracks matched.
  const { context } = loadHelper();
  const calls = [];
  context.updateGalleryMainControls = () => {};
  context.URL = URL;
  context.buildApiUrl = (view) => `/view-data?surface=albums&q=${encodeURIComponent(view.query || '')}&category=main_library`;
  context.fetch = async () => ({ ok: true, status: 200, json: async () => ({
    library_non_album_tracks: [{ path: 'C:/Music/Rarity/01.mp3', title: 'Apply Rarity Here' }],
  }) });
  context.openLooseTracksForLooseOnlySearch = () => calls.push('open Loose Tracks');
  context.renderLibraryLoader = () => calls.push(['loader', context.isLibraryLooseTracksSearchPending()]);
  context.state.view = { query: 'Apply Rarity Here', selected_artist: '' };
  assert.equal(context.isLibraryLooseTracksSearchPending(), true);

  await context.hydrateDeferredNonAlbumTracks({ libraryWide: true });

  assert.deepEqual(calls, ['open Loose Tracks', ['loader', false]]);
});

test('a loose-only match keeps the loader searching while its best-collection choice is pending', async () => {
  // FTC-LOOSE-OWNER-003: the loose-only opener leaves the page to that choice (FTC-GALLERY-NAV-042), so settling
  // the loader on the Loose Tracks answer showed "Nothing found" (during a scan) until the choice opened the page.
  const { context } = loadHelper();
  const loaders = [];
  context.updateGalleryMainControls = () => {};
  context.URL = URL;
  context.buildApiUrl = (view) => `/view-data?surface=albums&q=${encodeURIComponent(view.query || '')}&category=main_library`;
  context.fetch = async () => ({ ok: true, status: 200, json: async () => ({
    library_non_album_tracks: [{ path: 'C:/Music/Rarity/01.mp3', title: 'Apply Rarity Here' }],
  }) });
  context.openLooseTracksForLooseOnlySearch = () => {};
  context.renderLibraryLoader = () => loaders.push(context.isLibraryLooseTracksSearchPending());
  context.state.view = { query: 'Apply Rarity Here', selected_artist: '' };
  context.state.ui.customCollectionSearchAutoOpenQuery = 'Apply Rarity Here';

  await context.hydrateDeferredNonAlbumTracks({ libraryWide: true });

  assert.deepEqual(loaders, [true]);
  // The choice made (it opened the page, or declined), the search is settled.
  context.state.ui.customCollectionSearchAutoOpenQuery = '';
  assert.equal(context.isLibraryLooseTracksSearchPending(), false);
});

test('a search whose Loose Tracks wait runs out stops searching', () => {
  const { context } = loadHelper();
  const loaders = [];
  context.URL = URL;
  context.buildApiUrl = (view) => `/view-data?surface=albums&q=${encodeURIComponent(view.query || '')}`;
  context.renderLibraryLoader = () => loaders.push(context.isLibraryLooseTracksSearchPending());
  context.state.view = { query: 'still preparing', selected_artist: '' };
  const scopeKey = context.getLibraryNonAlbumScopeKey();
  const timers = [];
  context.scheduleBrowserTimeout = (callback) => timers.push(callback);
  // Every back-off step is taken; the last one finds no step left.
  const retry = () => context.scheduleDeferredNonAlbumRetry('library', scopeKey, () => true, retry);
  retry();
  while (timers.length) timers.shift()();

  assert.equal(context.isLibraryLooseTracksSearchPending(), false);
  assert.deepEqual(loaders, [false]);
});

test('a search starts its Loose Tracks request with the search and the indicator reuses it', async () => {
  // The follow-up used to start only after the gallery committed: a second
  // round trip (~0.5 s synthetic, 1-2 s real library) before the search settled.
  const { context } = loadHelper();
  const requested = [];
  context.updateGalleryMainControls = () => {};
  context.URL = URL;
  context.buildApiUrl = (view) => `/view-data?surface=albums&q=${encodeURIComponent(view.query || '')}`
    + `&artist=${encodeURIComponent(view.selected_artist || '')}&category=main_library`;
  context.fetch = async (url) => {
    requested.push(String(url));
    return { ok: true, status: 200, json: async () => ({ library_non_album_tracks: [{ path: 'C:/Music/x.mp3', title: 'Match' }] }) };
  };
  // The search request itself (no artist yet) starts the prefetch.
  context.prefetchLibraryNonAlbumSearch('/view-data?surface=albums&q=neal&category=main_library&gallery_scope=all');
  assert.equal(requested.length, 1);
  // Owner 2026-11-16: the searched list is the stored Loose Tracks filtered by the query, never a search page.
  const prefetched = new URL(requested[0], 'http://localhost');
  assert.equal(prefetched.pathname, '/library/loose-tracks');
  assert.equal(prefetched.searchParams.get('q'), 'neal');
  assert.equal(prefetched.searchParams.get('artist'), null);
  // The committed view auto-selected an artist; the indicator reuses the request.
  context.state.view = {
    query: 'neal', selected_artist: 'Neal Morse', visible_library_categories: ['main_library'], gallery_scope: 'all',
  };
  context.buildApiUrl = (view) => `/view-data?surface=albums&q=${encodeURIComponent(view.query || '')}`
    + `&artist=${encodeURIComponent(view.selected_artist || '')}&category=main_library&gallery_scope=all`;
  await context.hydrateDeferredNonAlbumTracks({ libraryWide: true });
  assert.equal(requested.length, 1);
  assert.equal(context.hasNonAlbumSearchMatches({ libraryWide: true }), true);
  // Non-search requests never prefetch.
  context.prefetchLibraryNonAlbumSearch('/view-data?surface=albums&category=main_library');
  assert.equal(requested.length, 1);
});

test('custom exceptions and named collections render collapsible subsections in the shared track table', () => {
  const { context } = loadHelper();
  const items = [
    { path: 'C:/Music/Mix/a.mp3', display_path: 'Mix/a.mp3', title: 'Song A', exception_type: 'Custom Collection', custom_collection_name: 'Road trip', is_problematic: true },
    { path: 'C:/Music/Other/b.mp3', display_path: 'Other/b.mp3', title: 'Song B', exception_type: 'Custom Collection', custom_collection_name: 'Quiet evening' },
    { path: 'C:/Music/Random/c.mp3', display_path: 'Random/c.mp3', title: 'Song C', exception_type: 'Random songs' },
  ];
  const markup = context.buildNonAlbumTrackSectionsMarkup(items);
  assert.equal((markup.match(/class="album-track-table(?:\s|")/g) || []).length, 1);
  for (const label of ['Custom Collection', 'Road trip', 'Quiet evening', 'Random songs']) {
    assert.ok(markup.includes(label), `missing subsection ${label}`);
  }
  for (const track of items) assert.ok(markup.includes(track.path), `missing track ${track.path}`);
  assert.match(markup, /aria-expanded="(?:true|false)"/);
  assert.match(markup, /data-cdt-column="problem"/);
  assert.match(markup, /aria-label="Open this track in Problematic Files"/);
  assert.doesNotMatch(markup, /collection-pill|collection-panel/);
});

test('non-album artist scope expands only aliases of the displayed family', () => {
  const { context } = loadHelper();
  const tracks = [
    { artist: 'Unknown', display_path: 'Rock/Alias/song.mp3' },
    { artist: 'Unknown', display_path: 'Rock/Family Alias/song.mp3' },
    { artist: 'Unknown', display_path: 'Rock/Family_Alias/song.mp3' },
    { artist: 'Unknown', display_path: 'Rock/Unrelated Alias/song.mp3' },
  ];
  context.state.view = {
    selected_artist: 'Canonical', related_artists: ['Family'], non_album_tracks: tracks,
    artist_family_filters: [
      { display_name: 'Canonical', variation_names: ['Canonical', 'Alias'] },
      { display_name: 'Family', variation_names: ['Family', 'Family Alias'] },
      { display_name: 'Unrelated', variation_names: ['Unrelated', 'Unrelated Alias'] },
    ],
  };
  assert.deepEqual(Array.from(context.getVisibleNonAlbumTracks()), tracks.slice(0, 3));
  context.state.view.selected_artist = 'Another Artist';
  context.state.view.related_artists = [];
  assert.deepEqual(Array.from(context.getVisibleNonAlbumTracks()), [],
    'retained aliases must not authorize tracks after the displayed artist changes');
});

test('a loose track shows its Latin form on the title\'s line, its translation under it and "Main feat. Guest • year" below', () => {
  const { context } = loadHelper();
  const title = (item) => context.buildNonAlbumTrackSectionsMarkup([{ path: 'C:/Music/Loose/One.mp3', duration_seconds: 200,
    exception_type: 'Non-album rarity', ...item }]).match(/<span class="album-track-table__title" data-hover-label="[^"]*">[\s\S]*?<\/span><\/span><\/span><\/div>/)[0];
  const all = title({ title: '星の港', title_transliteration: 'Hoshi no Minato', title_transliteration_language: 'jpn',
    title_translation: 'Harbor of Stars', artist: 'Aoyama Mio feat. Rin Takamori', year_label: '2004' });
  assert.match(all, /^<span class="album-track-table__title" data-hover-label="[^"]*">星の港<span class="album-track-table__transliteration" data-latin-language="jpn"><span aria-hidden="true">•<\/span>Hoshi no Minato<\/span><span class="album-track-table__translation" data-hover-label>Harbor of Stars<\/span><span class="album-track-table__secondary" data-hover-label="Aoyama Mio feat\. Rin Takamori • 2004"><span>Aoyama Mio feat\. <span class="album-track-table__credit-guest">Rin Takamori<\/span> • 2004<\/span><\/span>/);
  // Today's row: no Latin form, no translation, the dimmed artist and year.
  const plain = title({ title: 'Morning Static', artist: 'Velvet Harbor', year_label: '2001' });
  assert.doesNotMatch(plain, /transliteration|translation|credit-guest/);
  assert.match(plain, /<span>Velvet Harbor • 2001<\/span>/);
  assert.match(title({ title: 'Burning Cold', artist: 'Лесной Маяк feat. K.R.V.', year_label: '1998' }),
    /<span>Лесной Маяк feat\. <span class="album-track-table__credit-guest">K\.R\.V\.<\/span> • 1998<\/span>/);
});

test('non-album modal adapts ordered exception groups into one shared AlbumTrackTable', () => {
  const { context } = loadHelper();
  const markup = context.buildNonAlbumTrackSectionsMarkup([
    {
      path: 'C:/Music/Artist/Interview.mp3',
      display_path: 'Artist/Interview.mp3',
      title: 'An Interview',
      artist: 'Guest Artist',
      exception_type: 'Interview',
      duration_seconds: 95,
    },
    {
      path: 'C:/Music/Artist/Rarity.mp3',
      display_path: 'Artist/Rarity.mp3',
      title: 'Rare Song',
      artist: 'Main Artist feat. Guest',
      exception_type: 'Non-album rarity',
      duration_seconds: 245,
    },
  ]);

  assert.ok(
    markup.indexOf('>Non-album rarity<') < markup.indexOf('>Interviews<'),
    'rarities must render before interviews regardless of payload order',
  );
  assert.equal((markup.match(/class="album-track-table"/g) || []).length, 1);
  assert.equal((markup.match(/class="album-track-table__total"/g) || []).length, 1);
  assert.match(markup, /<div class="album-track-table" data-track-preference-columns data-track-field="rating" data-track-mobile="grouped" data-track-path-column /);
  assert.match(markup, /--cdt-columns: var\(--album-track-preference-columns\)/);
  assert.doesNotMatch(markup, /data-cdt-column="play"/);
  assert.match(markup, /data-cdt-column="number"/);
  assert.match(markup, /data-cdt-column="title"/);
  assert.match(markup, /data-cdt-column="path"/);
  assert.doesNotMatch(markup, /data-cdt-column="problem"/, 'no loose track is problematic, so the slot is removed');
  assert.match(markup, /data-cdt-column="duration"/);
  assert.match(
    markup,
    /compact-data-table-header"><div role="columnheader" data-cdt-column="number"[^>]*>#<\/div><div role="columnheader" data-cdt-column="title"[^>]*>Track<\/div><div role="columnheader" data-cdt-column="rating"[^>]*>Rating<\/div><div role="columnheader" data-cdt-column="plays"[^>]*>Plays<\/div><div role="columnheader" data-cdt-column="love"[^>]*>Love<\/div><div role="columnheader" data-cdt-column="path"[^>]*>File path<\/div><div role="columnheader" data-cdt-column="duration"[^>]*>Length<\/div>/,
  );
  assert.match(markup, /class="album-track-table__title" data-hover-label="[^"]*">Rare Song<span class="album-track-table__secondary" data-hover-label="Main Artist feat\. Guest"><span>Main Artist feat\. <span class="album-track-table__credit-guest">Guest<\/span><\/span>/);
  // Owner (11-29): the section header carries no length; the totals below the table already give it.
  assert.match(markup, /album-track-table__disc-title">Non-album rarity<\/span><span class="album-track-table__disc-count">1 track<\/span><\/summary>/);
  assert.doesNotMatch(markup, /album-track-table__disc-length/);
  assert.match(markup, /data-track-row-path="C:\/Music\/Artist\/Rarity\.mp3"/);
  assert.match(markup, /class="play-track-button album-track-table__play"/);
  assert.match(markup, /data-cdt-column="number"[^>]*><span class="album-track-table__number-play"><span class="album-track-table__number">1<\/span><button class="play-track-button/);
  assert.match(markup, /Artist\/Rarity\.mp3/);
  assert.doesNotMatch(markup, /non-album-type-cell/);
  assert.match(markup, /class="track-duration"[^>]*>4:05<\/span>/);
  assert.match(markup, /Total Length: 5:40/);

  const rarityOnly = context.buildNonAlbumTrackSectionsMarkup([{
    path: 'C:/Music/Artist/Rarity.mp3',
    title: 'Rare Song',
    artist: 'Main Artist',
    exception_type: 'Non-album rarity',
  }]);
  assert.match(rarityOnly, />Non-album rarity</);
  assert.doesNotMatch(rarityOnly, /data-track-path-column/, 'without a display path the File path column is absent');
  const withYear = context.buildNonAlbumTrackSectionsMarkup([{ path: 'C:/Music/A.mp3', title: 'Song', artist: 'Band', year_label: '2024', exception_type: 'Interview' }]);
  assert.match(withYear, /class="album-track-table__title" data-hover-label="[^"]*">Song<span class="album-track-table__secondary" data-hover-label="Band • 2024"><span>Band • 2024</);
  assert.doesNotMatch(rarityOnly, />Interviews</);

  const otherOnly = context.buildNonAlbumTrackSectionsMarkup([{
    path: 'C:/Music/Artist/Albumless.mp3',
    title: 'Albumless Song',
    artist: 'Main Artist',
    album: '',
    exception_type: '',
    reason_label: 'Unmarked',
  }]);
  assert.match(otherOnly, />Other</);
  assert.doesNotMatch(otherOnly, />Loose tracks</);

  const missingMetadata = context.buildNonAlbumTrackSectionsMarkup([{
    path: 'C:\\Music\\Unsorted\\Artist - Possible Song.flac',
    file_name: 'Artist - Possible Song.flac',
    display_path: 'Unsorted\\Artist - Possible Song.flac',
    title: '',
    artist: '',
    exception_type: '',
  }]);
  assert.match(missingMetadata, /class="album-track-table__title" data-hover-label="[^"]*">Artist - Possible Song\.flac/);
  assert.doesNotMatch(missingMetadata, /Unknown track|Unknown Artist/);
});

test('Loose Tracks highlights current title and artist matches using the shared table style', () => {
  const { context } = loadHelper();
  const items = [
    { path: 'a.mp3', title: 'Apply Rarity Here', artist: 'Fixture Artist' },
    { path: 'b.mp3', title: 'Other Song', artist: 'Rarity Guest' },
    { path: 'c.mp3', title: 'Unrelated Song', artist: 'Other Artist' },
  ];
  context.state.view.query = '  RARITY  ';
  const rows = context.buildNonAlbumTrackRowsMarkup(items, 0);
  assert.deepEqual(Array.from(rows, row => row.isSearchMatch), [true, true, false]);
  const markup = context.buildNonAlbumTrackSectionsMarkup(items);
  assert.equal((markup.match(/album-track-table__row--search-match/g) || []).length, 2);
  assert.equal((markup.match(/data-track-search-match="true"/g) || []).length, 2);
  context.state.view.query = 'unrelated';
  assert.deepEqual(Array.from(context.buildNonAlbumTrackRowsMarkup(items, 0), row => row.isSearchMatch), [false, false, true]);
  context.state.view.query = '';
  assert.doesNotMatch(context.buildNonAlbumTrackSectionsMarkup(items), /album-track-table__row--search-match/);
});

test('Loose Tracks highlights filename and album artist matches but not folder-only text', () => {
  const { context } = loadHelper();
  const items = [
    {
      path: 'C:\\Music\\ДДТ\\folder-only.mp3',
      filename: 'folder-only.mp3',
      title: 'Попса',
      artist: 'VA',
      album_artist: 'VA',
    },
    {
      path: 'C:\\Music\\Other\\ДДТ online.mp3',
      filename: 'ДДТ online.mp3',
      title: 'Other Song',
      artist: 'VA',
      album_artist: 'VA',
    },
    {
      path: 'C:\\Music\\Other\\guest.mp3',
      filename: 'guest.mp3',
      title: 'Guest Song',
      artist: 'VA',
      album_artist: 'ДДТ',
    },
  ];
  context.state.view.query = 'ДДТ';

  assert.deepEqual(
    Array.from(context.buildNonAlbumTrackRowsMarkup(items, 0), row => row.isSearchMatch),
    [false, true, true],
  );
});

function createAlbumCard(viewport, options = {}) {
  const card = new FakeElement('album-card');
  card.offsetTop = Number(options.cardTop || 0);
  card.offsetLeft = Number(options.cardLeft || 0);
  card.offsetParent = viewport;
  card.offsetWidth = 240;
  card.offsetHeight = 360;
  const cover = new FakeElement('cover');
  cover.offsetTop = Number(options.coverTop || 0);
  cover.offsetLeft = Number(options.coverLeft || 0);
  cover.offsetWidth = Number(options.coverWidth || 220);
  cover.offsetHeight = Number(options.coverHeight || 220);
  cover.offsetParent = card;
  card.cover = cover;
  return card;
}

{
  const { context } = loadHelper();
  const imageElement = new FakeElement('cover-image');
  imageElement.dataset = {};
  imageElement.attributes = {
    'data-cover-ref': 'C:/covers/local-primary-1.jpg',
    'data-remote-cover-url': 'https://images.example/primary-1-thumb.jpg',
  };
  imageElement.getAttribute = (name) => imageElement.attributes[name] || '';
  context.buildRemoteCoverLookupImageUrl = (url, _key, { preview } = {}) => (
    `/utilities/cover-lookup/remote-image?url=${encodeURIComponent(url)}${preview ? '&size=480' : ''}`
  );
  context.handleAlbumDisplayCoverImageError(imageElement);
  assert.equal(
    context.state.coverFailures.localDisplayPaths['C:/covers/local-primary-1.jpg'],
    true,
  );
  assert.equal(imageElement.dataset.remoteCoverTried, '1');
  // FTC-COVERS-019 (hosted 46228813754): the fallback asked the provider directly from the browser. It goes
  // through the app's own remote-image proxy; the page never requests a third-party host. It is the small picture.
  assert.equal(
    imageElement.src,
    `/utilities/cover-lookup/remote-image?url=${encodeURIComponent('https://images.example/primary-1-thumb.jpg')}&size=480`,
  );
}

test('an online cover is drawn small on cards and in Album Details, and whole in the viewer', () => {
  const { context } = loadHelper();
  context.buildRemoteCoverLookupImageUrl = (url, _key, { preview } = {}) => `${url}${preview ? '?size=480' : ''}`;
  const full = 'https://images.example/full.jpg';
  const thumbnail = 'https://images.example/thumbnail.jpg';
  for (const remote_cover_thumbnail_url of [thumbnail, null]) {
    const album = { name: 'Online', remote_cover_url: full, remote_cover_thumbnail_url };
    assert.equal(context.buildAlbumDisplayCoverUrl(album), `${remote_cover_thumbnail_url || full}?size=480`);
    assert.equal(context.buildAlbumLightboxCoverUrl(album), full);
  }
});

{
  const { context } = loadHelper();
  const imageElement = new FakeElement('cover-image');
  imageElement.dataset = {};
  imageElement.attributes = {
    'data-cover-ref': 'C:/covers/local-primary-1.jpg',
  };
  imageElement.getAttribute = (name) => imageElement.attributes[name] || '';
  imageElement.closest = (selector) => (selector === '.album-card' ? new FakeElement('album-card') : null);
  let replacedWith = null;
  imageElement.replaceWith = (node) => {
    replacedWith = node;
  };
  context.handleAlbumDisplayCoverImageError(imageElement);
  assert.equal(
    context.state.coverFailures.localDisplayPaths['C:/covers/local-primary-1.jpg'],
    true,
  );
  assert.equal(replacedWith?.className, 'cover-placeholder cover-placeholder-blank');
  assert.equal(replacedWith?.attributes['aria-hidden'], 'true');
  assert.equal(replacedWith?.textContent, undefined);
}

test('revoked gallery object URL requeues its production cover without blacklisting the local path', () => {
  const { context } = loadHelper();
  const imageElement = new FakeElement('cover-image');
  const productionUrl = '/cover/C%3A%2Fcovers%2Flocal-primary-1.jpg?size=480&v=fixture';
  imageElement.src = 'blob:http://127.0.0.1/revoked-cover';
  imageElement.currentSrc = imageElement.src;
  imageElement.attributes = {
    'data-cover-ref': 'C:/covers/local-primary-1.jpg',
    'data-production-cover-src': productionUrl,
    'data-gallery-cover-priority': 'visible',
  };
  const enqueues = [];
  const releases = [];
  context.galleryCoverPreviewCache = {
    releaseImageObjectUrl(image) { releases.push(image); },
  };
  context.galleryCoverLoadScheduler = {
    enqueue(url, options) {
      enqueues.push({ url, options });
      return Promise.resolve();
    },
  };

  context.handleAlbumDisplayCoverImageError(imageElement);

  assert.equal(context.state.coverFailures.localDisplayPaths['C:/covers/local-primary-1.jpg'], undefined);
  assert.equal(imageElement.getAttribute('data-gallery-cover-object-retry'), '1');
  assert.equal(enqueues.length, 1);
  assert.equal(enqueues[0].url, productionUrl);
  assert.equal(enqueues[0].options.image, imageElement);
  assert.equal(enqueues[0].options.priority, 'visible');
  assert.deepEqual(releases, [imageElement]);

  imageElement.complete = true;
  imageElement.naturalWidth = 480;
  context.handleAlbumDisplayCoverImageLoad(imageElement);
  assert.equal(imageElement.getAttribute('data-gallery-cover-object-retry'), '');
});

async function flushLightboxPromises() {
  await Promise.resolve();
  await Promise.resolve();
  await new Promise((resolve) => setImmediate(resolve));
}

{
  const { context } = loadHelper();
  const imageElement = new FakeElement('album-cover-image');
  imageElement.complete = false;
  imageElement.naturalWidth = 0;

  assert.equal(context.markAlbumDisplayCoverImagePending(imageElement), true);
  assert.equal(imageElement.attributes['data-cover-visual-state'], 'pending');
  assert.equal(imageElement.attributes['aria-hidden'], 'true');
  assert.equal(context.handleAlbumDisplayCoverImageLoad(imageElement), false);
  assert.equal(imageElement.attributes['data-cover-visual-state'], 'pending');

  imageElement.complete = true;
  imageElement.naturalWidth = 480;
  assert.equal(context.handleAlbumDisplayCoverImageLoad(imageElement), true);
  assert.equal(imageElement.attributes['data-cover-visual-state'], 'ready');
  assert.equal(imageElement.attributes['aria-hidden'], undefined);
}

test('a successful gallery cover load clears a stale local cover failure', () => {
  const { context } = loadHelper();
  const coverRef = 'C:/covers/reconnected-drive-cover.jpg';
  const imageElement = new FakeElement('reconnected-drive-cover');
  imageElement.complete = true;
  imageElement.naturalWidth = 480;
  imageElement.setAttribute('data-cover-ref', coverRef);
  imageElement.currentSrc = `/cover/${encodeURIComponent(coverRef)}?size=480`;
  imageElement.src = imageElement.currentSrc;
  context.rememberFailedLocalDisplayCoverRef(coverRef);

  assert.equal(context.handleAlbumDisplayCoverImageLoad(imageElement), true);
  assert.match(
    context.buildAlbumDisplayCoverUrl({ cover_ref: coverRef }),
    /^\/cover\/C%3A%2Fcovers%2Freconnected-drive-cover\.jpg\?size=480&v=/,
  );
});

test('a successful remote fallback does not clear the failed local cover path', () => {
  const { context } = loadHelper();
  const coverRef = 'C:/covers/still-unavailable.jpg';
  const imageElement = new FakeElement('remote-cover-fallback');
  imageElement.complete = true;
  imageElement.naturalWidth = 480;
  imageElement.setAttribute('data-cover-ref', coverRef);
  imageElement.currentSrc = 'https://images.example/fallback.jpg';
  imageElement.src = imageElement.currentSrc;
  context.rememberFailedLocalDisplayCoverRef(coverRef);

  assert.equal(context.handleAlbumDisplayCoverImageLoad(imageElement), true);
  assert.equal(context.buildAlbumDisplayCoverUrl({ cover_ref: coverRef }), '');
});

test('album cover load records native decode readiness and clears the prior source timestamp', async () => {
  const { context } = loadHelper();
  let resolveDecode;
  const releases = [];
  context.galleryCoverPreviewCache = {
    releaseImageObjectUrl(image) { releases.push(image); },
  };
  context.performance = { now: () => 4321.25 };
  const imageElement = new FakeElement('timed-album-cover-image');
  imageElement.complete = true;
  imageElement.naturalWidth = 480;
  imageElement.currentSrc = '/cover/current?size=480';
  imageElement.src = imageElement.currentSrc;
  imageElement.decode = () => new Promise((resolve) => {
    resolveDecode = resolve;
  });
  imageElement.setAttribute('data-cover-decoded-at-ms', '100');

  assert.equal(context.markAlbumDisplayCoverImagePending(imageElement), true);
  assert.equal(imageElement.getAttribute('data-cover-decoded-at-ms'), '');
  assert.equal(context.handleAlbumDisplayCoverImageLoad(imageElement), true);
  assert.equal(imageElement.getAttribute('data-cover-decoded-at-ms'), '');
  assert.deepEqual(releases, [], 'the blob must remain retained until native decoding settles');

  resolveDecode();
  await flushLightboxPromises();
  assert.deepEqual(releases, [imageElement]);
  assert.equal(imageElement.getAttribute('data-cover-decoded-at-ms'), '4321.25');
});

test('album cover decode readiness ignores a stale source completion', async () => {
  const { context } = loadHelper();
  let resolveDecode;
  context.performance = { now: () => 9876.5 };
  const imageElement = new FakeElement('stale-timed-album-cover-image');
  imageElement.complete = true;
  imageElement.naturalWidth = 480;
  imageElement.currentSrc = '/cover/first?size=480';
  imageElement.src = imageElement.currentSrc;
  imageElement.decode = () => new Promise((resolve) => {
    resolveDecode = resolve;
  });

  assert.equal(context.handleAlbumDisplayCoverImageLoad(imageElement), true);
  imageElement.currentSrc = '/cover/second?size=480';
  imageElement.src = imageElement.currentSrc;
  resolveDecode();
  await flushLightboxPromises();
  assert.equal(imageElement.getAttribute('data-cover-decoded-at-ms'), '');
});

{
  const { context } = loadHelper();
  const imageElement = new FakeElement('track-modal-cover-image');
  const visual = new FakeElement('track-modal-cover-visual');
  const lightboxTrigger = new FakeElement('track-modal-cover-button');
  lightboxTrigger.disabled = false;
  lightboxTrigger.attributes = {
    'data-open-lightbox': '1',
    'data-cover-src': '/cover/missing',
    'data-cover-preview-src': '/cover/missing?size=480',
    'data-cover-alt': 'Album cover',
    'data-lightbox-gallery': 'visible',
  };
  lightboxTrigger.removeAttribute = (name) => {
    delete lightboxTrigger.attributes[name];
  };
  visual.classList.add('is-loading');
  visual.closest = (selector) => (selector === '[data-open-lightbox="1"]' ? lightboxTrigger : null);
  imageElement.closest = (selector) => (selector === '.track-modal-cover-visual' ? visual : null);
  imageElement.getAttribute = () => '';
  let finalPlaceholder = null;
  visual.replaceWith = (node) => {
    finalPlaceholder = node;
  };

  context.handleAlbumDisplayCoverImageError(imageElement);

  assert.equal(finalPlaceholder?.className, 'cover-placeholder');
  assert.equal(finalPlaceholder?.textContent, 'No cover art');
  assert.equal(lightboxTrigger.disabled, true);
  assert.equal(lightboxTrigger.attributes['data-open-lightbox'], undefined);
  assert.equal(lightboxTrigger.attributes['data-cover-src'], undefined);
  assert.equal(lightboxTrigger.attributes['data-cover-preview-src'], undefined);
  assert.equal(lightboxTrigger.attributes['data-cover-alt'], undefined);
  assert.equal(lightboxTrigger.attributes['data-lightbox-gallery'], undefined);
}

test('lightbox stays pending through decode and falls back when full-source decode fails', async () => {
  const { context } = loadHelper();
  const image = new FakeElement('image-lightbox-image');
  const loading = new FakeElement('image-lightbox-loading');
  image.src = '';
  image.alt = '';
  image.hidden = false;
  const removeImageAttribute = image.removeAttribute.bind(image);
  image.removeAttribute = (name) => {
    if (name === 'src') image.src = '';
    removeImageAttribute(name);
  };
  context.getLightboxElements = () => ({ image, loading, overlay: new FakeElement('image-lightbox') });
  context.setLightboxZoom = () => {};
  context.state.lightbox = {
    items: [],
    currentIndex: -1,
    loadToken: 0,
  };

  assert.equal(context.showStandaloneLightboxItem({
    src: '/cover/joseph?full=1',
    previewSrc: '/cover/joseph?size=480',
    remoteSrc: '/remote-cover?album=joseph',
    alt: 'Album cover for Joseph: Part One - The Dreamer',
  }), true);
  assert.equal(image.src, '');
  assert.equal(image.hidden, true);
  assert.equal(image.alt, '');
  assert.equal(image.getAttribute('aria-hidden'), 'true');
  assert.equal(loading.hidden, false, 'the accessible loading indicator should replace the hidden image');
  assert.equal(context.__preloaders[0].src, '/cover/joseph?full=1');

  context.__preloaders[0].onload();
  assert.equal(image.src, '', 'preloader load must not reveal the image before decode completes');
  assert.equal(image.hidden, true);
  assert.equal(loading.hidden, false);
  context.__preloaders[0].rejectDecode(new Error('full source decode failed'));
  await flushLightboxPromises();
  assert.match(context.__preloaders[1].src, /^\/cover\/joseph\?full=1&_album_haven_retry=/);
  context.__preloaders[1].onerror();
  assert.equal(context.__preloaders[2].src, '/cover/joseph?size=480', 'a failed full source should preload the proven preview source');
  context.__preloaders[2].onload();
  assert.equal(image.hidden, true, 'preview must also remain pending through decode');
  context.__preloaders[2].resolveDecode();
  await flushLightboxPromises();
  assert.equal(image.src, '/cover/joseph?size=480');
  assert.equal(image.hidden, false);
  assert.equal(image.alt, 'Album cover for Joseph: Part One - The Dreamer');
  assert.equal(image.getAttribute('aria-hidden'), '');
  assert.equal(loading.hidden, true);
});

function loadLightboxForPreloads() {
  const { context } = loadHelper();
  const image = new FakeElement('image-lightbox-image');
  const loading = new FakeElement('image-lightbox-loading');
  image.src = '';
  image.hidden = true;
  const removeImageAttribute = image.removeAttribute.bind(image);
  image.removeAttribute = (name) => {
    if (name === 'src') image.src = '';
    removeImageAttribute(name);
  };
  context.getLightboxElements = () => ({ image, loading, overlay: new FakeElement('image-lightbox') });
  context.setLightboxZoom = () => {};
  context.state.lightbox = { items: [], currentIndex: -1, loadToken: 0, openingPreview: null };
  return { context, image, loading };
}

test('a preloaded, decoded full-size picture shows the moment the viewer opens, with no download', () => {
  // Owner 2026-12-09: "when I click into full size i don't want to see it being loading long time".
  const { context, image, loading } = loadLightboxForPreloads();
  context.claimFullSizeArtPreload = (url) => (url === '/cover?selection_id=a' ? { decoded: true, ready: Promise.resolve(true) } : null);
  assert.equal(context.showStandaloneLightboxItem({ src: '/cover?selection_id=a', previewSrc: '/cover?selection_id=a&size=480' }), true);
  assert.equal(image.src, '/cover?selection_id=a');
  assert.equal(image.hidden, false);
  assert.equal(loading.hidden, true);
  assert.deepEqual(context.__preloaders, [], 'no second download');
});

test('opened before its preload finishes, the viewer shows the clicked preview at once, then full size once decoded', async () => {
  const { context, image, loading } = loadLightboxForPreloads();
  let finish;
  const running = { decoded: false, ready: new Promise((resolve) => { finish = resolve; }) };
  context.claimFullSizeArtPreload = () => running;
  context.state.lightbox.openingPreview = { src: '/cover?selection_id=a', preview: 'blob:shown-preview' };
  context.showStandaloneLightboxItem({ src: '/cover?selection_id=a', previewSrc: '/cover?selection_id=a&size=480' });
  assert.equal(image.src, 'blob:shown-preview', 'the decoded preview it was clicked on');
  assert.equal(image.hidden, false);
  assert.equal(loading.hidden, true, 'never a spinner');
  assert.deepEqual(context.__preloaders, [], 'the running preload is awaited, not started again');
  finish(true);
  await flushLightboxPromises();
  assert.equal(image.src, '/cover?selection_id=a');
  assert.equal(image.hidden, false);
  assert.equal(context.state.lightbox.openingPreview, null, 'the clicked preview is used once');
});

test('a full-size preload that fails falls back to the viewer download of that picture', async () => {
  const { context, image } = loadLightboxForPreloads();
  context.claimFullSizeArtPreload = () => ({ decoded: false, ready: Promise.resolve(false) });
  context.showStandaloneLightboxItem({ src: '/cover?selection_id=a', previewSrc: '/cover?selection_id=a&size=480' });
  await flushLightboxPromises();
  assert.equal(context.__preloaders[0].src, '/cover?selection_id=a');
  context.__preloaders[0].onload();
  context.__preloaders[0].resolveDecode();
  await flushLightboxPromises();
  assert.equal(image.src, '/cover?selection_id=a');
  assert.equal(image.hidden, false);
});

// Offline, a cover the player alone has shown is kept only at the display size.
for (const opened of ['from its decoded picture in Album Details', 'with no picture on the page']) {
  test(`with only the small cover kept, Album Details and the full-size viewer show it, opened ${opened}`, async () => {
    const { context, image, loading } = loadLightboxForPreloads();
    const error = new FakeElement('image-lightbox-error');
    const retry = new FakeElement('image-lightbox-retry');
    error.hidden = true;
    retry.hidden = true;
    const overlay = new FakeElement('image-lightbox');
    context.getLightboxElements = () => ({ image, loading, error, retry, overlay });
    const album = { key: 'album', name: 'Album', cover_ref: 'cover-reference' };
    const small = context.buildAlbumDisplayCoverUrl(album);
    assert.match(small, /^\/cover\/cover-reference\?size=480&v=/, 'the picture Album Details shows');

    const details = new FakeElement('album-details-cover');
    details.src = small;
    details.getBoundingClientRect = () => ({ width: 640 });
    const failing = { decode: () => Promise.reject(new Error('not kept')) };
    await context.sharpenAlbumDetailsCover(details, album, () => true, { devicePixelRatio: 1, createImage: () => failing });
    assert.match(failing.src, /size=1000/, 'a sharper picture was asked for');
    assert.equal(details.src, small);

    const [item] = context.buildLightboxGalleryItemsForAlbum(album);
    if (opened.startsWith('from')) context.state.lightbox.openingPreview = { src: item.src, preview: small };
    context.showStandaloneLightboxItem(item);
    if (opened.startsWith('from')) assert.equal(image.src, small, 'shown at once');
    // The original and its one repeat fail; the small cover is the next source.
    context.__preloaders[0].onerror();
    context.__preloaders[1].onerror();
    assert.equal(context.__preloaders[2].src, small);
    context.__preloaders[2].onload();
    context.__preloaders[2].resolveDecode();
    await flushLightboxPromises();

    assert.equal(image.src, small);
    assert.equal(image.hidden, false);
    assert.equal(loading.hidden, true);
    assert.equal(error.hidden, true, 'no missing-cover message');
    assert.equal(retry.hidden, false);
    assert.equal(retry.textContent, 'Retry full-size cover');
  });
}

test('lightbox exhausts broken sources without a native broken image and retries full source on reopen', async () => {
  const { context } = loadHelper();
  const image = new FakeElement('image-lightbox-image');
  const loading = new FakeElement('image-lightbox-loading');
  image.src = '';
  const removeImageAttribute = image.removeAttribute.bind(image);
  image.removeAttribute = (name) => {
    if (name === 'src') image.src = '';
    removeImageAttribute(name);
  };
  context.getLightboxElements = () => ({ image, loading, overlay: new FakeElement('image-lightbox') });
  context.setLightboxZoom = () => {};
  context.state.lightbox = { items: [], currentIndex: -1, loadToken: 0 };

  context.showStandaloneLightboxItem({
    src: '/cover/joseph?full=1',
    previewSrc: '/cover/joseph?size=480',
    remoteSrc: '/remote-cover?album=joseph',
  });
  context.__preloaders[0].onerror();
  context.__preloaders[1].onerror();
  context.__preloaders[2].onerror();
  assert.equal(context.__preloaders[3].src, '/remote-cover?album=joseph', 'the remote source should remain the final image fallback');
  context.__preloaders[3].onerror();
  assert.equal(image.src, '');
  assert.equal(image.hidden, true, 'an exhausted fallback chain must not leave the browser broken-image icon visible');
  assert.equal(loading.hidden, true, 'terminal exhaustion must not leave a false loading status');

  assert.equal(context.showStandaloneLightboxItem({
    src: '/cover/joseph?full=1',
    previewSrc: '/cover/joseph?size=480',
    remoteSrc: '/remote-cover?album=joseph',
  }), true);
  assert.equal(
    context.__preloaders[4].src,
    '/cover/joseph?full=1',
    'each explicit reopen should retry the full source after a transient failure',
  );
  context.__preloaders[4].onload();
  assert.equal(image.hidden, true);
  context.__preloaders[4].resolveDecode();
  await flushLightboxPromises();
  assert.equal(image.src, '/cover/joseph?full=1');
  assert.equal(image.hidden, false);
  assert.equal(image.alt, 'Full-size album cover');
  assert.equal(image.getAttribute('aria-hidden'), '');
  assert.equal(loading.hidden, true);
});

test('lightbox bounds stalled sources and exposes an explicit retry after exhaustion', () => {
  const { context } = loadHelper();
  const image = new FakeElement('image-lightbox-image');
  const loading = new FakeElement('image-lightbox-loading');
  const error = new FakeElement('image-lightbox-error');
  const status = new FakeElement('image-lightbox-status');
  const retry = new FakeElement('image-lightbox-retry');
  const timers = new Map();
  const delays = [];
  let nextTimerId = 0;

  image.src = '';
  const removeImageAttribute = image.removeAttribute.bind(image);
  image.removeAttribute = (name) => {
    if (name === 'src') image.src = '';
    removeImageAttribute(name);
  };
  context.getLightboxElements = () => ({
    image,
    loading,
    error,
    status,
    retry,
    overlay: new FakeElement('image-lightbox'),
  });
  context.setLightboxZoom = () => {};
  context.scheduleBrowserTimeout = (callback, delay) => {
    const timerId = ++nextTimerId;
    delays.push(delay);
    timers.set(timerId, callback);
    return timerId;
  };
  context.clearBrowserTimeout = (timerId) => timers.delete(timerId);
  context.state.lightbox = { items: [], currentIndex: -1, loadToken: 0 };

  const runNextTimer = () => {
    const nextTimer = timers.entries().next().value;
    assert.ok(nextTimer, 'an active source attempt should have a timeout');
    const [timerId, callback] = nextTimer;
    timers.delete(timerId);
    callback();
  };

  assert.equal(context.showStandaloneLightboxItem({
    src: '/cover/iliad?full=1',
    previewSrc: '/cover/iliad?size=480',
    remoteSrc: '/remote-cover?album=iliad',
    alt: 'Album cover for A Grand Piano Extravaganza',
  }), true);
  assert.equal(timers.size, 1, 'the full-size source must have a bounded load attempt');
  assert.equal(loading.hidden, false);
  assert.equal(error.hidden, true);
  assert.equal(retry.hidden, true);

  runNextTimer();
  assert.equal(context.__preloaders[1].src, '/cover/iliad?size=480');
  runNextTimer();
  assert.equal(context.__preloaders[2].src, '/remote-cover?album=iliad');
  runNextTimer();

  assert.equal(image.hidden, true);
  assert.equal(loading.hidden, true, 'terminal failure must stop the loading indicator');
  assert.equal(error.hidden, false, 'terminal failure should expose the retryable error state');
  assert.equal(status.textContent, 'Cover could not be loaded.');
  assert.equal(retry.hidden, false);
  assert.ok(delays.every((delay) => delay === 8000), 'every source attempt must use the fixed bound');

  assert.equal(context.retryActiveLightboxImage(), true);
  assert.match(context.__preloaders[3].src, /^\/cover\/iliad\?full=1&_album_haven_retry=/);
  assert.equal(error.hidden, true);
  assert.equal(loading.hidden, false);
  assert.equal(retry.hidden, true);
});

test('local full-size failure retries once then keeps the preview visible with manual recovery', async () => {
  const { context } = loadHelper();
  const image = new FakeElement('image-lightbox-image');
  const loading = new FakeElement('image-lightbox-loading');
  const error = new FakeElement('image-lightbox-error');
  const status = new FakeElement('image-lightbox-status');
  const retry = new FakeElement('image-lightbox-retry');
  const timers = new Map();
  let nextTimerId = 0;

  image.src = '';
  const removeImageAttribute = image.removeAttribute.bind(image);
  image.removeAttribute = (name) => {
    if (name === 'src') image.src = '';
    removeImageAttribute(name);
  };
  context.getLightboxElements = () => ({
    image,
    loading,
    error,
    status,
    retry,
    overlay: new FakeElement('image-lightbox'),
  });
  context.setLightboxZoom = () => {};
  context.scheduleBrowserTimeout = (callback, delay) => {
    const timerId = ++nextTimerId;
    timers.set(timerId, { callback, delay });
    return timerId;
  };
  context.clearBrowserTimeout = (timerId) => timers.delete(timerId);
  context.state.lightbox = { items: [], currentIndex: -1, loadToken: 0 };

  const fullSource = '/cover/C%3A%2FMusic%2FIliad%2FA%20Grand%20Piano%20Extravaganza%2Fcover.jpg?v=cov-008';
  const previewSource = `${fullSource}&size=480`;
  context.showStandaloneLightboxItem({
    src: fullSource,
    previewSrc: previewSource,
    alt: 'Album cover for A Grand Piano Extravaganza',
  });

  context.__preloaders[0].onerror();
  assert.equal(context.__preloaders.length, 1, 'the first local failure should schedule one same-source retry');
  assert.deepEqual([...timers.values()].map((timer) => timer.delay), [150]);

  const automaticRetry = timers.values().next().value;
  timers.clear();
  automaticRetry.callback();
  assert.match(context.__preloaders[1].src, /_album_haven_retry=/);
  context.__preloaders[1].onerror();
  assert.equal(context.__preloaders[2].src, previewSource);
  context.__preloaders[2].onload();
  context.__preloaders[2].resolveDecode();
  await flushLightboxPromises();

  assert.equal(image.src, previewSource);
  assert.equal(image.hidden, false);
  assert.equal(retry.hidden, false);
  assert.match(retry.textContent, /retry full-size cover/i);

  assert.equal(context.retryActiveLightboxImage(), true);
  assert.equal(image.src, previewSource, 'manual retry must preserve the usable preview');
  assert.equal(image.hidden, false);
  assert.match(context.__preloaders[3].src, /_album_haven_retry=/);
});

test('stale navigation and close-like invalidation during decode cannot reveal an old source', async () => {
  const { context } = loadHelper();
  const image = new FakeElement('image-lightbox-image');
  const loading = new FakeElement('image-lightbox-loading');
  image.src = '';
  const removeImageAttribute = image.removeAttribute.bind(image);
  image.removeAttribute = (name) => {
    if (name === 'src') image.src = '';
    removeImageAttribute(name);
  };
  context.getLightboxElements = () => ({ image, loading, overlay: new FakeElement('image-lightbox') });
  context.setLightboxZoom = () => {};
  context.state.lightbox = { items: [], currentIndex: -1, loadToken: 0 };

  context.showStandaloneLightboxItem({ src: '/cover/old', previewSrc: '/cover/old?size=480' });
  const staleLoader = context.__preloaders[0];
  staleLoader.onload();
  assert.equal(image.hidden, true);
  context.showStandaloneLightboxItem({ src: '/cover/new', previewSrc: '/cover/new?size=480' });
  staleLoader.resolveDecode();
  await flushLightboxPromises();
  assert.equal(image.src, '', 'a queued event from the previous item must not commit after navigation');
  assert.equal(image.hidden, true);
  context.__preloaders[1].onload();
  context.__preloaders[1].resolveDecode();
  await flushLightboxPromises();
  assert.equal(image.src, '/cover/new');

  context.showStandaloneLightboxItem({ src: '/cover/closing' });
  const closingLoader = context.__preloaders[2];
  closingLoader.onload();
  context.state.lightbox.loadToken += 1;
  context.cancelActiveLightboxPreloader();
  loading.hidden = true;
  closingLoader.resolveDecode();
  await flushLightboxPromises();
  assert.equal(image.src, '', 'a decode completing after close invalidation must not reveal its source');
  assert.equal(image.hidden, true);
});

{
  const { context, viewport, glow, flushAnimationFrame } = loadHelper();
  const card = createAlbumCard(viewport, { cardTop: 20, cardLeft: 24, coverTop: 0, coverLeft: 0 });
  let positionCalls = 0;
  const originalPositioner = context.positionGalleryFocusGlow;
  context.positionGalleryFocusGlow = (...args) => {
    positionCalls += 1;
    return originalPositioner(...args);
  };

  context.scheduleGalleryFocusGlow(card);
  flushAnimationFrame();
  assert.equal(positionCalls, 1);
  assert.equal(glow.style.left, '134px');
  assert.equal(glow.style.top, '130px');
  assert.equal(context.state.gallery.focusGlowVisible, true);

  context.scheduleGalleryFocusGlow(card, { force: true });
  flushAnimationFrame();
  assert.equal(positionCalls, 1);
}

{
  const { context, viewport, glow, flushAnimationFrame } = loadHelper();
  const card = createAlbumCard(viewport, { cardTop: 20, cardLeft: 24, coverTop: 0, coverLeft: 0 });

  context.scheduleGalleryFocusGlow(card);
  flushAnimationFrame();
  assert.equal(glow.style.left, '134px');

  viewport.clientWidth = 980;
  context.scheduleGalleryFocusGlow(card, { force: true });
  flushAnimationFrame();
  assert.equal(glow.style.left, '134px');
  assert.equal(context.state.gallery.focusGlowKey, '134:130:220:220:980:620');
}

{
  const { context, viewport, flushAnimationFrame } = loadHelper();
  const card = createAlbumCard(viewport, { cardTop: 20, cardLeft: 24, coverTop: 0, coverLeft: 0 });
  let metricsCalls = 0;
  const originalMetrics = context.getGalleryFocusGlowMetrics;
  context.getGalleryFocusGlowMetrics = (...args) => {
    metricsCalls += 1;
    return originalMetrics(...args);
  };

  context.scheduleGalleryFocusGlow(card);
  flushAnimationFrame();
  assert.equal(metricsCalls, 1);
}

{
  const { context } = loadHelper();
  const url = context.buildCoverUrl('C:/covers/primary-1.jpg', { size: 320 });
  assert.equal(
    url,
    '/cover/C%3A%2Fcovers%2Fprimary-1.jpg?size=320&v=epoch-6',
  );
  context.__now += 300000;
  assert.equal(
    context.buildCoverUrl('C:/covers/primary-1.jpg', { size: 320 }),
    url,
    'a cover URL must stay pinned for the app session even when the revalidation epoch rolls over',
  );
}

test('buildCoverUrl lets a known content hash win over a refresh stamp only when asked', () => {
  const { context } = loadHelper();
  context.state.coverRefreshTokens = { 'C:/a/cover-existing-2.jpg': '1794800056451' };
  assert.match(context.buildCoverUrl('C:/a/cover-existing-2.jpg', { revision: 'abc' }), /v=1794800056451$/);
  assert.match(
    context.buildCoverUrl('C:/a/cover-existing-2.jpg', { revision: 'abc', preferRevision: true }),
    /v=abc$/,
    'Cover Look Up cards keep their image when the file becomes the album cover',
  );
});

// Album Details draws its cover at 228-288 CSS px on desktop and the screen's width on a phone; at a
// phone's density the 480 display variant is enlarged two to three times, so that cover takes 1000.
test('Album Details asks for the 1000 cover only where the 480 one would be enlarged', () => {
  const { context } = loadHelper();
  const album = { cover_ref: 'C:/covers/front.jpg', cover_revision: 'a'.repeat(64) };
  const sharp = context.buildAlbumDetailsSharpCoverUrl(album, 390, 3);
  assert.equal(new URL(sharp, 'http://test').searchParams.get('size'), '1000');
  assert.equal(new URL(sharp, 'http://test').searchParams.get('v'), 'a'.repeat(64));
  assert.equal(context.buildAlbumDetailsSharpCoverUrl(album, 288, 1.5), '', '432 device px: 480 is enough');
  assert.equal(context.buildAlbumDetailsSharpCoverUrl(album, 288, 2) !== '', true, '576 device px');
  assert.equal(
    context.buildAlbumDetailsSharpCoverUrl({ remote_cover_url: 'https://example.test/front.jpg' }, 390, 3),
    '',
    'a remote cover has no local tiers',
  );
});

test('at a phone density Album Details gets 1000 while the gallery stays 480, and at density 1 both stay 480', () => {
  const { context } = loadHelper();
  context.devicePixelRatio = 3;
  const album = { cover_ref: 'C:/covers/front.jpg', cover_revision: 'c'.repeat(64) };
  const size = (url) => new URL(url, 'http://test').searchParams.get('size');

  assert.equal(size(context.buildAlbumDisplayCoverUrl(album)), '480', 'gallery tiles never take the larger tier');
  assert.equal(size(context.buildAlbumDetailsSharpCoverUrl(album, 390, 3)), '1000');
  assert.equal(context.buildAlbumDetailsSharpCoverUrl(album, 390, 1), '', 'density 1: Album Details keeps 480');
});

function sharpenCase({ drawnWidth = 390, density = 3, decodes = true, stillShown = () => true, sharpAlready = '' } = {}) {
  const { context } = loadHelper();
  const album = { cover_ref: 'C:/covers/front.jpg', cover_revision: 'b'.repeat(64) };
  const attributes = new Map(sharpAlready ? [['data-sharp-cover-src', sharpAlready]] : []);
  const image = {
    src: '/cover/front?size=480',
    getBoundingClientRect: () => ({ width: drawnWidth }),
    getAttribute: (name) => attributes.get(name) ?? null,
    setAttribute: (name, value) => attributes.set(name, String(value)),
  };
  const loads = [];
  const createImage = () => {
    const loader = { src: '', decode: () => (decodes ? Promise.resolve() : Promise.reject(new Error('EncodingError'))) };
    loads.push(loader);
    return loader;
  };
  const done = context.sharpenAlbumDetailsCover(image, album, stillShown, { devicePixelRatio: density, createImage });
  return { context, image, loads, done, attributes };
}

test('a shown Album Details cover takes the 1000 tier once it has decoded off the page', async () => {
  const { image, loads, done, attributes } = sharpenCase();
  await done;
  assert.equal(loads.length, 1);
  assert.equal(new URL(loads[0].src, 'http://test').searchParams.get('size'), '1000');
  assert.equal(image.src, loads[0].src, 'the shown image swaps to the decoded tier, never to one still loading');
  assert.equal(attributes.get('data-sharp-cover-src'), loads[0].src);
});

test('the sharp tier is not loaded where 480 suffices, nor again, and never lands on a cover that moved on', async () => {
  const desktop = sharpenCase({ drawnWidth: 288, density: 1.5 });
  await desktop.done;
  assert.equal(desktop.loads.length, 0);

  const first = sharpenCase();
  await first.done;
  const again = sharpenCase({ sharpAlready: first.loads[0].src });
  await again.done;
  assert.equal(again.loads.length, 0, 'its own load after the swap asks for nothing more');

  const replaced = sharpenCase({ stillShown: () => false });
  await replaced.done;
  assert.equal(replaced.image.src, '/cover/front?size=480');

  const failed = sharpenCase({ decodes: false });
  await failed.done;
  assert.equal(failed.image.src, '/cover/front?size=480', 'a tier that cannot decode leaves the shown cover');
});

test('buildCoverUrl keeps one server process cover identity stable across browser epochs', () => {
  const buildUrlForProcess = (coverCacheToken, now) => {
    const { context } = loadHelper();
    context.__now = now;
    context.window = context;
    context.__ALBUM_HAVEN_BOOTSTRAP_PAYLOAD__ = {
      bootstrap: { coverCacheToken },
    };
    return context.buildCoverUrl('C:/covers/primary-1.jpg', { size: 320 });
  };

  const firstProcessUrl = buildUrlForProcess('process-a', 1800000);
  const secondProcessUrl = buildUrlForProcess('process-b', 1800000);
  const repeatedFirstProcessUrl = buildUrlForProcess('process-a', 2100000);
  const readVersionToken = (url) => new URL(url, 'http://127.0.0.1').searchParams.get('v');

  assert.equal(readVersionToken(firstProcessUrl), 'process-process-a');
  assert.equal(readVersionToken(secondProcessUrl), 'process-process-b');
  assert.notEqual(secondProcessUrl, firstProcessUrl);
  assert.equal(repeatedFirstProcessUrl, firstProcessUrl);
});

test('album display cover rejects a canonical preview URL for a different local cover', () => {
  const { context } = loadHelper();
  const stalePreviewUrl = '/cover/C%3A%2Fmusic%2FKaipa%2FArt%2Fback.jpg?size=480&v=old-revision';

  const url = context.buildAlbumDisplayCoverUrl({
    key: 'kaipa::kaipa::1975',
    name: 'Kaipa',
    album_artist: 'Kaipa',
    cover_ref: 'C:/music/Kaipa/cover.jpg',
    cover_preview_url: stalePreviewUrl,
  });
  const parsed = new URL(url, 'http://127.0.0.1');

  assert.notEqual(url, stalePreviewUrl);
  assert.equal(parsed.pathname, `/cover/${encodeURIComponent('C:/music/Kaipa/cover.jpg')}`);
});

test('album display cover rejects an older preview revision for the current local cover', () => {
  const { context } = loadHelper();
  const stalePreviewUrl = '/cover/C%3A%2Fmusic%2FKaipa%2Fcover.jpg?size=480&v=old-revision';

  const url = context.buildAlbumDisplayCoverUrl({
    key: 'kaipa::kaipa::1975',
    name: 'Kaipa',
    album_artist: 'Kaipa',
    cover_ref: 'C:/music/Kaipa/cover.jpg',
    cover_preview_url: stalePreviewUrl,
    cover_revision: 'selected-front-revision',
  });
  const parsed = new URL(url, 'http://127.0.0.1');

  assert.notEqual(url, stalePreviewUrl);
  assert.equal(parsed.pathname, `/cover/${encodeURIComponent('C:/music/Kaipa/cover.jpg')}`);
  assert.equal(parsed.searchParams.get('v'), 'selected-front-revision');
});

test('album display cover uses a server preview when a compact payload omits the private path', () => {
  const { context } = loadHelper();
  const canonicalPreviewUrl = '/cover/opaque-preview?size=480&v=preview-revision';

  assert.equal(
    context.buildAlbumDisplayCoverUrl({
      key: 'notification-summary',
      name: 'Notification summary',
      album_artist: 'Artist',
      cover_preview_url: canonicalPreviewUrl,
    }),
    canonicalPreviewUrl,
  );
});

test('markAlbumCoverRefsFresh preserves authoritative album and track cover revisions', () => {
  const { context } = loadHelper();
  const album = {
    key: 'kaipa::kaipa::1975',
    name: 'Kaipa',
    album_artist: 'Kaipa',
    cover_ref: 'C:/music/Kaipa/cover.jpg',
    cover_revision: 'authoritative-album-revision',
    tracks: [{
      cover_ref: 'C:/music/Kaipa/track-cover.jpg',
      cover_revision: 'authoritative-track-revision',
    }],
  };

  context.markAlbumCoverRefsFresh([album]);

  assert.equal(
    context.state.coverRefreshTokens[album.cover_ref],
    'authoritative-album-revision',
  );
  assert.equal(
    context.state.coverRefreshTokens[album.tracks[0].cover_ref],
    'authoritative-track-revision',
  );
  assert.equal(
    new URL(context.buildAlbumDisplayCoverUrl(album), 'http://127.0.0.1').searchParams.get('v'),
    'authoritative-album-revision',
  );
  assert.equal(
    new URL(context.buildAlbumLightboxCoverUrl(album), 'http://127.0.0.1').searchParams.get('v'),
    'authoritative-album-revision',
  );
});

test('markAlbumCoverRefsFresh keeps transient refresh tokens when revisions are absent', () => {
  const { context } = loadHelper();
  const album = {
    cover_ref: 'C:/music/Kaipa/cover.jpg',
    tracks: [{ cover_ref: 'C:/music/Kaipa/track-cover.jpg' }],
  };

  context.markAlbumCoverRefsFresh([album]);

  assert.equal(context.state.coverRefreshTokens[album.cover_ref], context.__now);
  assert.equal(context.state.coverRefreshTokens[album.tracks[0].cover_ref], context.__now);
});

{
  const { context } = loadHelper();
  const url = context.buildAlbumDisplayCoverUrl({
    key: 'primary-1',
    name: 'Primary One',
    album_artist: 'Howard Shore',
    cover_ref: 'C:/covers/primary-1.jpg',
  });
  assert.equal(
    url,
    '/cover/C%3A%2Fcovers%2Fprimary-1.jpg?size=480&v=epoch-6',
  );
}

{
  const { context } = loadHelper();
  const canonicalPreviewUrl = '/cover/C%3A%2Fcovers%2Fprimary-1.jpg?size=480&v=epoch-6';
  const url = context.buildAlbumDisplayCoverUrl({
    key: 'primary-1',
    name: 'Primary One',
    album_artist: 'Howard Shore',
    cover_ref: 'C:/covers/primary-1.jpg',
    cover_preview_url: canonicalPreviewUrl,
  });
  assert.equal(
    url,
    canonicalPreviewUrl,
    'the runtime scheduler must preserve the server-authored production cover identity',
  );
  assert.equal(
    context.buildAlbumDisplayCoverUrl({
      key: 'primary-1',
      name: 'Primary One',
      album_artist: 'Howard Shore',
      cover_ref: 'C:/covers/primary-1.jpg',
    }),
    canonicalPreviewUrl,
    'full hydration must retain the preview identity after replacing the album object',
  );
  context.markAlbumCoverRefsFresh([{
    cover_ref: 'C:/covers/primary-1.jpg',
    tracks: [],
  }]);
  assert.notEqual(
    context.buildAlbumDisplayCoverUrl({
      key: 'primary-1',
      name: 'Primary One',
      album_artist: 'Howard Shore',
      cover_ref: 'C:/covers/primary-1.jpg',
      cover_preview_url: canonicalPreviewUrl,
    }),
    canonicalPreviewUrl,
    'an explicit cover refresh must supersede the startup epoch identity',
  );
}

{
  const { context } = loadHelper();
  const url = context.buildAlbumDisplayCoverUrl({
    key: 'primary-1',
    name: 'Primary One',
    album_artist: 'Howard Shore',
    cover_ref: 'C:/covers/primary-1.jpg',
    preview_only: true,
  });
  assert.equal(
    url,
    '/cover/C%3A%2Fcovers%2Fprimary-1.jpg?size=480&v=epoch-6',
  );
}

{
  const { context } = loadHelper();
  const url = context.buildAlbumDisplayCoverUrl({
    key: 'primary-1',
    name: 'Primary One',
    album_artist: 'Howard Shore',
    cover_ref: 'C:/covers/local-primary-1.jpg',
    remote_cover_url: 'https://images.example/primary-1.jpg',
    remote_cover_thumbnail_url: 'https://images.example/primary-1-thumb.jpg',
  });
  assert.equal(
    url,
    '/cover/C%3A%2Fcovers%2Flocal-primary-1.jpg?size=480&v=epoch-6',
  );
}

{
  const { context } = loadHelper();
  context.rememberFailedLocalDisplayCoverRef('C:/covers/local-primary-1.jpg');
  const url = context.buildAlbumDisplayCoverUrl({
    key: 'primary-1',
    name: 'Primary One',
    album_artist: 'Howard Shore',
    cover_ref: 'C:/covers/local-primary-1.jpg',
  });
  assert.equal(url, '');
}

{
  const { context } = loadHelper();
  context.buildRemoteCoverLookupImageUrl = (url) => `remote:${url}`;
  context.rememberFailedLocalDisplayCoverRef('C:/covers/local-primary-1.jpg');
  const url = context.buildAlbumDisplayCoverUrl({
    key: 'primary-1',
    name: 'Primary One',
    album_artist: 'Howard Shore',
    cover_ref: 'C:/covers/local-primary-1.jpg',
    remote_cover_url: 'https://images.example/primary-1.jpg',
    remote_cover_thumbnail_url: 'https://images.example/primary-1-thumb.jpg',
  });
  assert.equal(url, 'remote:https://images.example/primary-1-thumb.jpg');
}

{
  const { context } = loadHelper();
  context.buildRemoteCoverLookupImageUrl = (url) => `remote:${url}`;
  context.rememberFailedLocalDisplayCoverRef('C:/covers/local-primary-1.jpg');
  const url = context.buildAlbumDisplayCoverUrl({
    key: 'primary-1',
    name: 'Primary One',
    album_artist: 'Howard Shore',
    cover_ref: 'C:/covers/local-primary-1.jpg',
    remote_cover_thumbnail_url: 'https://images.example/primary-1-thumb.jpg',
  });
  assert.equal(url, 'remote:https://images.example/primary-1-thumb.jpg');
}

{
  const { context } = loadHelper();
  context.rememberFailedLocalDisplayCoverRef('C:/covers/local-primary-1.jpg');
  assert.equal(
    context.albumHasDisplayCover({
      key: 'primary-1',
      name: 'Primary One',
      album_artist: 'Howard Shore',
      cover_ref: 'C:/covers/local-primary-1.jpg',
      remote_cover_url: 'https://images.example/primary-1.jpg',
    }),
    true,
  );
}

{
  const { context } = loadHelper();
  assert.equal(
    context.albumHasDisplayCover({
      key: 'preview-only',
      name: 'Preview Only',
      album_artist: 'Howard Shore',
      cover_preview_url: '/cover/opaque?size=480&v=revision',
    }),
    true,
  );
}

{
  const { context } = loadHelper();
  context.rememberFailedLocalDisplayCoverRef('C:/covers/local-primary-1.jpg');
  assert.equal(
    context.albumHasDisplayCover({
      key: 'primary-1',
      name: 'Primary One',
      album_artist: 'Howard Shore',
      cover_ref: 'C:/covers/local-primary-1.jpg',
      remote_cover_thumbnail_url: 'https://images.example/primary-1-thumb.jpg',
    }),
    true,
  );
}

{
  const { context } = loadHelper();
  context.rememberFailedLocalDisplayCoverRef('C:/covers/local-primary-1.jpg');
  context.markAlbumCoverRefsFresh([
    {
      cover_ref: 'C:/covers/local-primary-1.jpg',
      tracks: [],
    },
  ]);
  const url = context.buildAlbumDisplayCoverUrl({
    key: 'primary-1',
    name: 'Primary One',
    album_artist: 'Howard Shore',
    cover_ref: 'C:/covers/local-primary-1.jpg',
  });
  assert.match(
    url,
    /^\/cover\/C%3A%2Fcovers%2Flocal-primary-1\.jpg\?size=480(?:&v=\d+)?$/,
  );
}

{
  const { context } = loadHelper();
  const url = context.buildAlbumLightboxCoverUrl({
    key: 'primary-1',
    name: 'Primary One',
    album_artist: 'Howard Shore',
    cover_ref: 'C:/covers/local-primary-1.jpg',
    remote_cover_url: 'https://images.example/primary-1.jpg',
    remote_cover_thumbnail_url: 'https://images.example/primary-1-thumb.jpg',
  });
  assert.equal(
    url,
    '/cover/C%3A%2Fcovers%2Flocal-primary-1.jpg?v=epoch-6',
  );
}

test('a saved loop previews its artwork at the display size and enlarges it at full size', () => {
  const { context } = loadHelper();
  const loop = { id: 'owned loop', title: 'Fake Loop Source', cover_url: '/cover?loop_id=owned%20loop' };
  assert.equal(context.buildAlbumDisplayCoverUrl(loop), '/cover?loop_id=owned%20loop&size=480');
  assert.equal(context.buildAlbumLightboxCoverUrl(loop), '/cover?loop_id=owned%20loop');
  assert.equal(context.albumHasDisplayCover(loop), true);
  assert.equal(context.buildAlbumDisplayCoverUrl({ id: 'bare-loop', cover_url: '' }), '');
});

{
  const { context } = loadHelper();
  context.state.view.primary_artist_groups = [
    {
      artist: 'Howard Shore',
      albums: [
        { key: 'primary-1', name: 'Primary One', album_artist: 'Howard Shore', cover_ref: 'C:/covers/primary-1.jpg' },
      ],
    },
  ];
  context.state.view.family_artist_groups = [
    {
      artist: 'Annie Lennox',
      albums: [
        { key: 'family-1', name: 'Family One', album_artist: 'Annie Lennox', cover_ref: 'C:/covers/family-1.jpg' },
      ],
    },
  ];
  context.state.view.artist_groups = [
    {
      artist: 'Howard Shore',
      albums: [
        { key: 'primary-1', name: 'Primary One', album_artist: 'Howard Shore', cover_ref: 'C:/covers/primary-1.jpg' },
      ],
    },
    {
      artist: 'Annie Lennox',
      albums: [
        { key: 'family-1', name: 'Family One', album_artist: 'Annie Lennox', cover_ref: 'C:/covers/family-1.jpg' },
      ],
    },
    {
      artist: 'Unrelated Match',
      albums: [
        { key: 'other-1', name: 'Other One', album_artist: 'Unrelated Match', cover_ref: 'C:/covers/other-1.jpg' },
      ],
    },
  ];

  const items = context.getLightboxGalleryItems();
  assert.equal(
    Array.from(items, (item) => item.key).join('|'),
    'primary-1::Primary One::Howard Shore|family-1::Family One::Annie Lennox',
  );
  assert.equal(items[0].src, '/cover/C%3A%2Fcovers%2Fprimary-1.jpg?v=epoch-6');
}

test('legacy Gallery options no longer owns source switches or New Arrivals navigation', () => {
  const { context } = loadHelper();
  if (typeof context.renderGalleryOptionsMenu === 'function') {
    context.renderGalleryOptionsMenu();
    const legacyMenu = context.document.getElementById('gallery-options-menu');
    assert.doesNotMatch(legacyMenu?.innerHTML || '', /data-gallery-category-toggle=/);
    assert.doesNotMatch(legacyMenu?.innerHTML || '', /data-open-(?:new-arrivals|main-gallery)=/);
  }
  assert.doesNotMatch(helperSource, /data-open-(?:new-arrivals|main-gallery)=/);
  assert.doesNotMatch(bootstrapGalleryHandlersSource, /data-open-(?:new-arrivals|main-gallery)=/);
  assert.doesNotMatch(bootstrapGalleryHandlersSource, /data-gallery-category-toggle/);

  vm.runInContext(galleryMainComponentsSource, context, { filename: galleryMainComponentsPath });
  const switches = ['main_library', 'new_arrivals', 'hoard'].map((source) => (
    context.buildGallerySwitchHtml({ id: `source-${source}`, source, label: source, checked: true })
  )).join('');
  assert.equal((switches.match(/role="switch"/g) || []).length, 3);
  assert.match(switches, /data-gallery-source="main_library"/);
  assert.match(switches, /data-gallery-source="new_arrivals"/);
  assert.match(switches, /data-gallery-source="hoard"/);
  assert.doesNotMatch(switches, /Open New Arrivals/);
});

{
  const { context } = loadHelper();
  const album = {
    key: 'arrival-album',
    allowed_actions: { 'library.files.edit_tags': true },
    move_availability: {
      available_actions: ['move_to_hoard', 'move_to_library'],
      actions: {
        move_to_hoard: { available: true, target_category: 'hoard' },
        move_to_library: { available: true, target_category: 'main_library' },
      },
    },
  };
  context.showAlbumCardContextMenu(12, 24, album);
  const menu = context.document.getElementById('album-card-context-menu');
  assert.equal(menu.albumContext, album);
  assert.match(menu.innerHTML, /data-album-card-action="edit-tags"/);
  assert.match(menu.innerHTML, /Open in File Explorer[\s\S]*Edit Tags/);
  assert.match(menu.innerHTML, /data-album-card-action="move_to_hoard"/);
  assert.match(menu.innerHTML, /Move to Hoard/);
  assert.match(menu.innerHTML, /data-album-card-action="move_to_library"/);
  assert.match(menu.innerHTML, /Move to Main Library/);
  assert.equal(context.__activatedSurfaces.length, 1);
  assert.equal(context.__activatedSurfaces[0].surface, menu);
  context.__activatedSurfaces[0].close();
  assert.equal(menu.hidden, true);
  assert.equal(menu.albumContext, null);
  assert.equal(context.__clearedSurfaces.at(-1), menu);
}

test('artist tree context menu retains its artist and exposes the scroll action', () => {
  const { context } = loadHelper();
  context.showArtistTreeContextMenu(18, 36, 'A Forest Of Stars');
  const menu = context.document.getElementById('artist-tree-context-menu');
  assert.equal(menu.dataset.artist, 'A Forest Of Stars');
  assert.match(menu.innerHTML, /data-artist-tree-action="scroll-to-artist"/);
  assert.match(menu.innerHTML, /Scroll to this artist/);
  assert.equal(menu.hidden, false);
});

// MusicBrainz Delivery 2, 5B: the Series tree's menu marks a series.
const SERIES_TREE = [
  { mbid: 'cendrel', name: 'Cendrel Projects', count: 4, kind: 'series', owner_kind: null },
  { mbid: 'pitchfork', name: 'Pitchfork: 10/10', count: 6, kind: 'series', owner_kind: 'series' },
];

test('5B: a series menu offers Series and Featured In, its current kind disabled, and no Hidden', () => {
  const { context } = loadHelper();
  context.resolveSeriesTreeItems = () => SERIES_TREE;
  assert.equal(context.showSeriesTreeContextMenu(18, 36, 'cendrel'), true);
  const menu = context.document.getElementById('artist-tree-context-menu');
  assert.equal(menu.dataset.series, 'cendrel');
  assert.equal(menu.dataset.artist, '');
  assert.equal(menu.hidden, false);
  assert.match(menu.innerHTML, /data-series-tree-kind="series" disabled aria-disabled="true">Mark as Series</);
  assert.match(menu.innerHTML, /data-series-tree-kind="featured_in">Mark as Featured In</);
  assert.doesNotMatch(menu.innerHTML, /MusicBrainz default|Hidden|Hide|scroll-to-artist/);
});

test('5B: the MusicBrainz default is offered only once the library owner has chosen a kind', () => {
  const { context } = loadHelper();
  context.resolveSeriesTreeItems = () => SERIES_TREE;
  context.showSeriesTreeContextMenu(18, 36, 'pitchfork');
  const menu = context.document.getElementById('artist-tree-context-menu');
  assert.match(menu.innerHTML, /data-series-tree-kind="">Use MusicBrainz default</);
  // The same menu then serves an artist again, without the series' choices.
  context.showArtistTreeContextMenu(18, 36, 'Agalloch');
  assert.equal(menu.dataset.series, '');
  assert.doesNotMatch(menu.innerHTML, /data-series-tree-kind/);
});

test('5B: a series not in the tree opens no menu', () => {
  const { context } = loadHelper();
  context.resolveSeriesTreeItems = () => SERIES_TREE;
  assert.equal(context.showSeriesTreeContextMenu(18, 36, 'unknown'), false);
  assert.equal(context.document.getElementById('artist-tree-context-menu'), null);
});

test('artist tree context menu preserves an open mobile artists drawer', () => {
  const { context } = loadHelper();
  context.state.ui.artistsDrawerOpen = true;

  context.showArtistTreeContextMenu(18, 36, 'Agalloch');

  const menu = context.document.getElementById('artist-tree-context-menu');
  assert.equal(menu.hidden, false);
  assert.equal(menu.dataset.artist, 'Agalloch');
  assert.deepEqual(context.__activatedSurfaces, []);
});

test('album context menu disables Edit Tags when the album lacks permission', () => {
  const { context } = loadHelper();
  context.showAlbumCardContextMenu(12, 24, {
    key: 'read-only-album',
    allowed_actions: { 'library.files.edit_tags': false },
  });
  const menu = context.document.getElementById('album-card-context-menu');
  assert.match(
    menu.innerHTML,
    /data-album-card-action="edit-tags"[^>]*disabled[^>]*aria-disabled="true"/,
  );
});


test('album rebuilt after a tag save keeps Edit Tags enabled from the session capability', () => {
  const { context } = loadHelper();
  context.window = { ...(context.window || {}), AlbumHavenCapabilities: { allows: key => key === 'library.files.edit_tags' } };
  const menu = () => context.document.getElementById('album-card-context-menu');
  const editTags = () => menu().innerHTML.match(/<button[^>]*data-album-card-action="edit-tags"[^>]*>/)[0];

  // Optimistic split/merge albums carry no allowed_actions.
  context.showAlbumCardContextMenu(12, 24, { key: 'ддт::ремиксы2' });
  assert.doesNotMatch(editTags(), /disabled/);
  assert.equal(context.canEditAlbumTags({ key: 'ддт::ремиксы2' }), true);

  context.showAlbumCardContextMenu(12, 24, { key: 'gone', inventory_status: 'missing' });
  assert.match(editTags(), /disabled/);
  context.window.AlbumHavenCapabilities = { allows: () => false };
  context.showAlbumCardContextMenu(12, 24, { key: 'listener-view' });
  assert.match(editTags(), /disabled/);
});

test('the album card a context menu opened from keeps its hover frame until the menu closes', () => {
  const { context } = loadHelper();
  // The card component owns the frame (gallery-card-component.test.js); the menu marks its card's key.
  const surfaces = [];
  context.setAlbumCardSurface = (surface, key = '') => surfaces.push([surface, key]);
  const card = (key) => ({ getAttribute: (name) => (name === 'data-gallery-card-key' ? key : null) });
  context.showAlbumCardContextMenu(12, 24, { key: 'first' }, card('first-card'));
  context.showAlbumCardContextMenu(12, 24, { key: 'second' }, card('second-card'));
  const menu = context.document.getElementById('album-card-context-menu');
  assert.equal(menu.dataset.originCardKey, 'second-card');
  context.hideAlbumCardContextMenu();
  assert.deepEqual(surfaces, [['context-menu', 'first-card'], ['context-menu', 'second-card'], ['context-menu', '']]);
  assert.equal(menu.dataset.originCardKey, '');
  // Edit Tags chosen in the menu frames the menu's card while the editor is open.
  assert.match(
    bootstrapGalleryHandlersSource,
    /const originCardKey = menu\?\.dataset\.originCardKey \|\| '';[\s\S]*?openTagEditor\(album, \{ tracksMode: 'all', originCardKey \}\)/,
  );
});

test('D2 row 37: on narrow layouts and mobile clients a long press offers only "Go to artist", one entry per credited artist', () => {
  for (const [mobile, narrow] of [[true, false], [false, true]]) {
    const { context } = loadHelper();
    context.isMobileClient = () => mobile;
    context.usesMobilePageLayout = () => narrow;
    const menu = () => context.document.getElementById('album-card-context-menu');
    context.showAlbumCardContextMenu(10, 20, {
      key: 'northlight & mira vale::between two skies', artist: 'Northlight & Mira Vale', album_artist: 'Northlight & Mira Vale',
      artist_credit_links: [{ name: 'Northlight', artist: 'Northlight', join: ' & ' }, { name: 'Mira Vale', artist: 'Mira Vale' }],
    });
    const items = [...menu().innerHTML.matchAll(/<button[^>]*data-album-card-action="([^"]+)"[^>]*data-go-to-artist="([^"]*)"[^>]*>([^<]*)</g)]
      .map((match) => match.slice(1));
    assert.deepEqual(items, [
      ['go-to-artist', 'Northlight', 'Go to artist: Northlight'],
      ['go-to-artist', 'Mira Vale', 'Go to artist: Mira Vale'],
    ]);
    assert.doesNotMatch(menu().innerHTML, /open-explorer|edit-tags|move_to_/);
    // Not the gallery's generic artist link, which would navigate without closing the menu.
    assert.doesNotMatch(menu().innerHTML, /data-open-artist/);
    assert.equal(menu().hidden, false);
    // One artist: one entry, named by the album artist.
    context.showAlbumCardContextMenu(10, 20, { key: 'northlight::night atlas', artist: 'Northlight', album_artist: 'Northlight' });
    assert.match(menu().innerHTML, /^<button[^>]*data-album-card-action="go-to-artist"[^>]*data-go-to-artist="Northlight"[^>]*>Go to artist: Northlight<\/button>$/);
    // A credit part outside the library has no gallery to go to.
    context.showAlbumCardContextMenu(10, 20, { key: 'x', artist: 'A & B', album_artist: 'A & B',
      artist_credit_links: [{ name: 'A', artist: 'A', join: ' & ' }, { name: 'B' }] });
    assert.equal((menu().innerHTML.match(/data-album-card-action="go-to-artist"/g) || []).length, 1);
  }
});

test('D2 row 37: "Go to artist" opens that artist\'s gallery', () => {
  assert.match(
    bootstrapGalleryHandlersSource,
    /if \(action === 'go-to-artist'\) \{\s*openArtistGallery\(albumAction\.getAttribute\('data-go-to-artist'\) \|\| ''\);\s*return;\s*\}/,
  );
});

test('backdrop tap retains its pointer origin through delayed touch click, but image drag does not close', () => {
  const { context } = loadHelper();
  const handlers = {}, timers = [];
  const overlay = { dataset: {}, addEventListener: (event, callback) => { handlers[event] = callback; } };
  context.scheduleBrowserTimeout = callback => timers.push(callback);
  context.bindOverlayPointerOrigin(overlay);
  handlers.pointerdown({ target: overlay });
  assert.equal(context.overlayClickStartedOnOverlay(overlay, { target: overlay }), true);
  handlers.click();
  timers.splice(0).forEach(callback => callback());
  assert.equal(context.overlayClickStartedOnOverlay(overlay, { target: overlay }), false);
  handlers.pointerdown({ target: {} });
  assert.equal(context.overlayClickStartedOnOverlay(overlay, { target: overlay }), false);
});

for (const allowed of [false, true, undefined]) {
  test(`duplicate Folder actions use the shared location capability for delegated and direct entry (${allowed === undefined ? 'legacy' : allowed ? 'allowed' : 'denied'})`, async () => {
    const requests = [], captures = [];
    let now = 1800000;
    const album = { key: 'duplicate-album', tracks: [{ path: 'owned-duplicate.flac' }] };
    const folder = {};
    const document = {
      readyState: 'loading',
      addEventListener: (name, handler, capture) => { if (name === 'click' && capture) captures.push(handler); },
      getElementById: id => id === 'capability-bootstrap' ? { textContent: JSON.stringify({
        allowed_actions: { 'library.files.open_location': allowed },
        denied_selectors: allowed ? [] : ['[data-open-track-modal-duplicate-folder]'],
      }) } : null,
    };
    const context = vm.createContext({ window: { document }, document, console, Date: { now: () => now },
      fetch: async (url, options) => { requests.push({ url, album: JSON.parse(options.body).album });
        return { ok: true, json: async () => ({ ok: true }) }; },
      showToast: () => assert.fail('location capability denial must not report a server error'),
      hideVersionContextMenu() {}, resolveTrackModalDuplicateSourceAlbum: () => album,
    });
    if (allowed !== undefined) vm.runInContext(fs.readFileSync(path.join(__dirname,
      '../../../music_app/static/js/capability-ui.js'), 'utf8'), context);
    vm.runInContext(helperSource, context);
    vm.runInContext(bootstrapGalleryHandlersSource, context);
    let stopped = false;
    const event = { target: { closest: selector => selector === '[data-open-track-modal-duplicate-folder="1"]'
      || selector === '[data-open-track-modal-duplicate-folder]' ? folder : null },
      preventDefault() {}, stopImmediatePropagation() { stopped = true; } };
    captures.forEach(handler => handler(event));
    if (!stopped) context.handleGalleryBootstrapClick(event);
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(stopped, allowed === false);
    assert.equal(requests.length, allowed === false ? 0 : 1);
    now += 750;
    await context.openAlbumInExplorer(album);
    assert.equal(requests.length, allowed === false ? 0 : 2);
    for (const request of requests) {
      assert.equal(request.url, '/open-album-location');
      assert.deepEqual(request.album, album);
    }
  });
}


test('Explorer dispatch ignores overlapping and rapid successful repeats without queueing them', async () => {
  const requests = [];
  let now = 1800000;
  let resolveFirstRequest;
  const firstResponse = new Promise((resolve) => { resolveFirstRequest = resolve; });
  const context = vm.createContext({
    window: {},
    Date: { now: () => now },
    console,
    ALBUM_MENU_LOG_PREFIX: '[test]',
    fetch: async () => {
      requests.push(true);
      if (requests.length === 1) return firstResponse;
      return { ok: true, json: async () => ({ ok: true }) };
    },
    showToast: () => assert.fail('successful Explorer dispatch must not show an error'),
  });
  vm.runInContext(helperSource, context);
  const album = { key: 'duplicate-album', open_directory_paths: ['C:\\Music\\Album'] };

  const first = context.openAlbumInExplorer(album);
  const repeated = context.openAlbumInExplorer(album);

  assert.equal(requests.length, 1);
  resolveFirstRequest({ ok: true, json: async () => ({ ok: true }) });
  await Promise.all([first, repeated]);

  await context.openAlbumInExplorer({
    key: 'other-album',
    open_directory_paths: ['D:\\Music\\Other Album'],
  });
  assert.equal(requests.length, 2);

  now += 749;
  await context.openAlbumInExplorer(album);
  assert.equal(requests.length, 2);

  now += 1;
  await context.openAlbumInExplorer(album);
  assert.equal(requests.length, 3);
});


test('Explorer dispatch allows an immediate retry after failure', async () => {
  const requests = [];
  const toasts = [];
  const context = vm.createContext({
    window: {},
    Date: { now: () => 1800000 },
    console,
    ALBUM_MENU_LOG_PREFIX: '[test]',
    fetch: async () => {
      requests.push(true);
      return requests.length === 1
        ? { ok: false, json: async () => ({ ok: false, error: 'Explorer unavailable' }) }
        : { ok: true, json: async () => ({ ok: true }) };
    },
    showToast: (message, type) => toasts.push({ message, type }),
  });
  vm.runInContext(helperSource, context);
  const album = { key: 'duplicate-album', open_directory_paths: ['C:\\Music\\Album'] };

  await context.openAlbumInExplorer(album);
  await context.openAlbumInExplorer(album);

  assert.equal(requests.length, 2);
  assert.deepEqual(toasts, [{ message: 'Explorer unavailable', type: 'error' }]);
});


test('paged root loose tracks remain visible outside the loaded artist window', () => {
  const { context } = loadHelper();
  const track = { artist: 'Later Artist', title: 'Loose track' };
  context.state.view = {
    selected_artist: '', gallery_page: { has_more: true, next_cursor: 'next' },
    artist_groups: [{ artist: 'First Artist', albums: [] }],
    artists_sidebar: [{ artist: 'First Artist' }, { artist: 'Later Artist' }],
    non_album_tracks: [track],
  };
  assert.deepEqual(Array.from(context.getVisibleNonAlbumTracks()), [track]);
});

test('gallery album menu offers Separate release for versions, not for unversioned albums', () => {
  const menu = { hidden: true, dataset: {}, style: {}, innerHTML: '' };
  const context = vm.createContext({
    console,
    albumEntries: () => [],
    sendToListItemHtml: () => '',
    state: { view: { manual_version_links: {} } },
    document: { getElementById: (id) => (id === 'album-card-context-menu' ? menu : null), createElement: () => menu, body: { appendChild() {} } },
    escapeHtml: (value) => String(value ?? ''),
    isMobileClient: () => false,
    usesMobilePageLayout: () => false,
    getAlbumIdentity: (album) => album.key,
    getAvailableAlbumMoveActions: () => [],
  });
  vm.runInContext(helperSource, context, { filename: helperPath });
  const sets = {
    original: [{ key: 'original' }, { key: 'remaster', tabLabel: 'Remastered' }, { key: 'live', tabLabel: 'Live' }],
    remaster: [{ key: 'original' }, { key: 'remaster', tabLabel: 'Remastered' }, { key: 'live', tabLabel: 'Live' }],
    single: [{ key: 'single' }],
  };
  context.getAlbumReleaseSet = (album) => ({ releases: sets[album.key] });

  context.showAlbumCardContextMenu(10, 20, { key: 'original' });
  assert.match(menu.innerHTML, /data-separate-release-key="remaster">Separate release: Remastered</);
  assert.match(menu.innerHTML, /data-separate-release-key="live">Separate release: Live</);

  context.showAlbumCardContextMenu(10, 20, { key: 'remaster' });
  assert.equal((menu.innerHTML.match(/separate-release"/g) || []).length, 1);
  assert.match(menu.innerHTML, /data-separate-release-key="remaster">Separate release</);

  context.showAlbumCardContextMenu(10, 20, { key: 'single' });
  assert.doesNotMatch(menu.innerHTML, /Separate release/);
});

// A gallery album lists no credited artists (`artists: []`) when its album artist is its only artist: the
// menu then matched no same-name album, and Mark as a version never showed (hosted Phase 7 FTC-CAP-AUDIT-016).
test('gallery album menu offers Mark as a version beside a same-name album of the same album artist', () => {
  const menu = { hidden: true, dataset: {}, style: {}, innerHTML: '' };
  const album = (key, year, name = 'Boundary Arrival') => ({ key, name, year, album_artist: 'Fixture Artist', artists: [] });
  const albums = [album('ba::2025', 2025), album('ba::2026', 2026), album('other', 2026, 'Other Album')];
  const context = vm.createContext({
    console,
    albumEntries: () => [],
    sendToListItemHtml: () => '',
    state: { view: { manual_version_links: {}, artist_groups: [{ artist: 'Fixture Artist', albums }] } },
    document: { getElementById: (id) => (id === 'album-card-context-menu' ? menu : null), createElement: () => menu, body: { appendChild() {} } },
    escapeHtml: (value) => String(value ?? ''),
    isMobileClient: () => false,
    usesMobilePageLayout: () => false,
    getAlbumIdentity: (item) => item.key,
    getAvailableAlbumMoveActions: () => [],
    getAlbumReleaseSet: (item) => ({ releases: [item] }),
    compareAlbumVariants: (left, right) => left.year - right.year,
  });
  vm.runInContext(helperSource, context, { filename: helperPath });
  context.flattenVisibleAlbums = () => albums;

  context.showAlbumCardContextMenu(10, 20, albums[1]);
  assert.match(menu.innerHTML, /data-album-card-action="mark-version">Mark as a version</);
  context.showAlbumCardContextMenu(10, 20, albums[2]);
  assert.doesNotMatch(menu.innerHTML, /mark-version/);
});

function loadVersionPicker({ details, view = {}, visible = [], releaseSet }) {
  const source = fs.readFileSync(path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'js', 'runtime', 'modal-and-overlay-helpers.js'), 'utf8');
  const calls = [];
  const context = vm.createContext({
    state: { view },
    escapeHtml: (value) => String(value ?? ''),
    compareAlbumVariants: () => 0,
    flattenVisibleAlbums: () => visible,
    fetchTrackModalAlbumDetails: async (key) => { calls.push(['details', key]); return details; },
    getAlbumReleaseSet: releaseSet,
    getManualVersionFamilyKeys: (key, links) => {
      const family = new Set([key]);
      Object.entries(links).forEach(([child, parent]) => { if (child === key || parent === key) { family.add(child); family.add(parent); } });
      return family;
    },
    markAlbumVersion: async (key, parentKey) => { calls.push(['mark', key, parentKey]); },
    unmarkAlbumVersion: async (key) => { calls.push(['unmark', key]); },
    ignoreAlbumVersion: async (key) => { calls.push(['separate', key]); },
    scheduleVersionGalleryRefresh: () => calls.push(['refresh']),
    showAppFormDialog: (options) => { calls.push(['dialog', options]); return Promise.resolve(true); },
  });
  useNavigationTree(context);
  vm.runInContext(source, context);
  return { context, calls };
}

async function mountVersionPicker(context, calls, album) {
  await context.openVersionPickerModal(album);
  const options = calls.find(([kind]) => kind === 'dialog')[1];
  let enabled = null;
  const listeners = {};
  const list = { innerHTML: '', removeAttribute() {} };
  const nodes = new Map();
  const content = {
    addEventListener: (name, handler) => { listeners[name] = handler; },
    removeEventListener() {},
    querySelector: () => list,
  };
  context.window.NavigationTree.setItemSelected = (node, value) => { node.selected = value; };
  options.onMount(content, { setSubmitEnabled: (value) => { enabled = value; } });
  await new Promise((resolve) => setTimeout(resolve, 0));
  const click = (key) => {
    const node = nodes.get(key) || { key, getAttribute: () => key };
    nodes.set(key, node);
    listeners.click({ target: { closest: () => node } });
    return node;
  };
  return { options, list, click, enabled: () => enabled };
}

test('Mark As A Version lists the album details candidates that share tracks, with every current version selected', async () => {
  // Owner (11-09, INT-007 / UI-11 / UI-VERSION-ROWS): an album that already is a version (linked or automatic)
  // showed unselected. The gallery loads version rules lazily and folds versions into one card, so the picker reads
  // the album's own details.
  const album = { key: 'ayreon::electric castle', name: 'Into The Electric Castle', album_artist: 'Ayreon' };
  const remix = { key: 'ayreon::electric castle remix', name: 'Into The Electric Castle (Remix)', album_artist: 'Ayreon', shares_tracks: true };
  const live = { key: 'ayreon::electric castle live', name: 'Into The Electric Castle (Live)', album_artist: 'Ayreon', shares_tracks: true };
  const other = { key: 'ayreon::electric castle other', name: 'Into The Electric Castle', album_artist: 'Ayreon', shares_tracks: false };
  const { context, calls } = loadVersionPicker({
    details: { release_candidates: [album, remix, live, other], release_candidate_rules: { manual_version_links: { [album.key]: remix.key } } },
    // The automatic version (live) groups with it; the remix is linked in the album's own rules only.
    releaseSet: (value) => ({ releases: [value, live] }),
  });
  const picker = await mountVersionPicker(context, calls, album);
  assert.equal(picker.options.description, 'Select the albums that are versions of Into The Electric Castle.');
  assert.match(picker.list.innerHTML, /data-version-picker-target="ayreon::electric castle remix"/);
  assert.match(picker.list.innerHTML, /data-version-picker-target="ayreon::electric castle live"/);
  assert.doesNotMatch(picker.list.innerHTML, /electric castle other/, 'same name, different songs');
  for (const key of [remix.key, live.key]) {
    assert.match(picker.list.innerHTML, new RegExp(`class="[^"]* is-selected[^"]*"[^>]*data-version-picker-target="${key}" aria-current="true"`), key);
  }
  assert.equal(picker.enabled(), null, 'nothing changed yet');
});

test('Mark As A Version shows each album cover, taken from the gallery copy of the album', async () => {
  // Owner (11-09): the selected 20th Anniversary Edition showed an empty artbox. Release candidates are headers only,
  // so the gallery's copy of the same album supplies the artwork.
  const album = { key: 'ayreon::castle', name: 'Into The Electric Castle', album_artist: 'Ayreon' };
  const edition = { key: 'ayreon::castle 20th', name: 'Into The Electric Castle (20th Anniversary Edition)', album_artist: 'Ayreon', shares_tracks: true };
  const { context, calls } = loadVersionPicker({
    details: { release_candidates: [album, edition], release_candidate_rules: {} },
    visible: [{ key: edition.key, name: edition.name, cover_path: 'N:/Ayreon/2018/cover.jpg' }],
    releaseSet: (value) => ({ releases: [value, edition] }),
  });
  context.buildUtilityAlbumArtbox = (item) => `<img data-cover="${item.cover_path || ''}">`;
  const picker = await mountVersionPicker(context, calls, album);
  assert.match(picker.list.innerHTML, /<img data-cover="N:\/Ayreon\/2018\/cover\.jpg">/);
  assert.match(picker.list.innerHTML, /20th Anniversary Edition/);
});

test('Mark As A Version saves the changed selection in the background: link, unlink, or separate', async () => {
  const album = { key: 'a', name: 'Album', album_artist: 'Artist' };
  const candidates = ['linked', 'automatic', 'new'].map((key) => ({ key, name: 'Album', album_artist: 'Artist', shares_tracks: true }));
  const { context, calls } = loadVersionPicker({
    details: { release_candidates: [album, ...candidates], release_candidate_rules: { manual_version_links: { linked: 'a' } } },
    releaseSet: (value) => ({ releases: [value, candidates[1]] }),
  });
  const picker = await mountVersionPicker(context, calls, album);
  picker.click('linked');
  picker.click('automatic');
  picker.click('new');
  assert.equal(picker.enabled(), true);
  // UI-11 (owner): Save closes at once; nothing waits for the server.
  assert.equal(picker.options.onSubmit(), true);
  await new Promise((resolve) => setTimeout(resolve, 0));
  assert.deepEqual(JSON.parse(JSON.stringify(calls.filter(([kind]) => ['mark', 'unmark', 'separate'].includes(kind)))).sort(), [
    ['mark', 'new', 'a'],
    ['separate', 'automatic'],
    ['unmark', 'linked'],
  ]);
});

function useNavigationTree(context) {
  const fs = require('node:fs');
  const path = require('node:path');
  const root = path.join(__dirname, '..', '..', '..');
  const template = fs.readFileSync(path.join(root, 'music_app/templates/components/navigation-tree-item.html'), 'utf8');
  const treeContext = { document: { getElementById: (id) => (id === 'navigation-tree-item-template' ? { textContent: template } : null) } };
  treeContext.window = treeContext;
  vm.createContext(treeContext);
  vm.runInContext(fs.readFileSync(path.join(root, 'music_app/static/js/navigation-tree.js'), 'utf8'), treeContext);
  context.window = { ...(context.window || {}), NavigationTree: treeContext.NavigationTree };
  context.buildUtilityAlbumArtbox = () => '<span class="utility-detail-cover"></span>';
  return context;
}

test('INT-007: an album already marked as a version is selected in Mark As A Version', () => {
  const { context } = loadHelper();
  useNavigationTree(context);
  context.state.view.manual_version_links = { 'helloween::remaster': 'helloween::original', 'other::x': 'other::y' };
  assert.deepEqual([...context.getLinkedVersionKeys('helloween::original')], ['helloween::remaster']);
  assert.deepEqual([...context.getLinkedVersionKeys('helloween::remaster')], ['helloween::original']);
  const html = context.buildVersionPickerListHtml(
    [{ key: 'helloween::remaster', name: 'Helloween' }, { key: 'helloween::live', name: 'Helloween' }],
    context.getLinkedVersionKeys('helloween::original'),
  );
  // The owner asked for the split-release choice's element: the wide navigation-tree item.
  const items = html.split('</button>').filter((part) => part.includes('data-version-picker-target'));
  assert.equal(items.length, 2);
  assert.match(items[0], /navigation-tree-item--wide[^"]*is-selected is-active"[^>]*data-navigation-tree-item="wide"[^>]*data-version-picker-target="helloween::remaster"/);
  assert.match(items[0], /aria-current="true"/);
  assert.doesNotMatch(items[1], /is-selected|aria-current/);
  assert.match(items[1], /data-version-picker-target="helloween::live"/);
  const template = require('node:fs').readFileSync(require('node:path').join(__dirname, '../../../music_app/templates/partials/app-form-modal.html'), 'utf8');
  assert.match(template, /action_button\('Close', class_name='app-form-close', id='app-form-close'/);
});

// Review fix (release 0.12.0): Save in Mark As A Version applies every change quietly, then refreshes the gallery
// once and shows one toast; a failed change is still reported.
function loadVersionPickerSave(failing = new Set()) {
  const { context } = loadHelper();
  const calls = { requests: [], toasts: [], refreshes: 0 };
  const change = (name, message) => async (key, ...rest) => {
    const options = rest.find((value) => value && typeof value === 'object') || {};
    calls.requests.push([name, key]);
    if (failing.has(key)) {
      if (!options.quiet) calls.toasts.push([`${name} failed`, 'error']);
      throw new Error(`${name} failed for ${key}`);
    }
    if (options.quiet) return message;
    calls.toasts.push([message, 'success']);
    calls.refreshes += 1;
    return message;
  };
  context.markAlbumVersion = change('mark', 'Album marked as a version.');
  context.unmarkAlbumVersion = change('unmark', 'Album is no longer manually marked as a version.');
  context.ignoreAlbumVersion = change('ignore', 'Release separated. The rule is listed in Settings › Rules.');
  context.scheduleVersionGalleryRefresh = () => { calls.refreshes += 1; };
  context.showToast = (message, tone) => calls.toasts.push([message, tone]);
  return { context, calls };
}

test('Mark As A Version Save refreshes the gallery once and shows one toast for all its changes', async () => {
  const { context, calls } = loadVersionPickerSave();
  const album = { key: 'artist::original' };
  const current = new Set(['artist::linked', 'artist::auto']);
  const links = { 'artist::linked': 'artist::original' };
  context.applyVersionPickerChanges(album, { current, links }, new Set(['artist::new-a', 'artist::new-b']));
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(calls.requests, [
    ['mark', 'artist::new-a'], ['mark', 'artist::new-b'], ['unmark', 'artist::linked'], ['ignore', 'artist::auto'],
  ]);
  assert.equal(calls.refreshes, 1);
  assert.deepEqual(calls.toasts, [['4 version changes saved.', 'success']]);
});

test('Mark As A Version Save keeps the single-change message and reports a failed change', async () => {
  const single = loadVersionPickerSave();
  single.context.applyVersionPickerChanges({ key: 'a' }, { current: new Set(['b']), links: { b: 'a' } }, new Set());
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(single.calls.toasts, [['Album is no longer manually marked as a version.', 'success']]);

  const failing = loadVersionPickerSave(new Set(['x']));
  failing.context.applyVersionPickerChanges({ key: 'a' }, { current: new Set(), links: {} }, new Set(['x', 'y']));
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(failing.calls.requests, [['mark', 'x'], ['mark', 'y']], 'a failed change does not drop the rest');
  assert.equal(failing.calls.refreshes, 1);
  assert.deepEqual(failing.calls.toasts, [['1 of 2 version changes failed: mark failed for x', 'error']]);
});

// Request-capture contract (tests/ci/bounded-interactions.json): loose-track hydration builds its
// URL with the real view helpers, coalesces repeated opens, and never asks again once hydrated.
const {
  assertInteractionRequests, createRequestCapture, jsonResponse, measureInteractionContract,
} = require('../helpers/request-capture');
const viewStateHelpersPath = path.join(path.dirname(helperPath), 'view-state-helpers.js');

test('request capture: loose-track hydration requests each scope once', async () => {
  const id = 'js:runtime/modal-and-overlay-helpers.js#fetchNonAlbumPayload';
  await measureInteractionContract(id, {
    setup(opens) {
      const { context } = loadHelper();
      context.URL = URL;
      context.URLSearchParams = URLSearchParams;
      context.updateGalleryMainControls = () => {};
      vm.runInContext(fs.readFileSync(viewStateHelpersPath, 'utf8'), context, { filename: viewStateHelpersPath });
      const capture = createRequestCapture(() => jsonResponse({ non_album_tracks: [], library_non_album_tracks: [] }));
      context.fetch = capture.fetch;
      return { capture, context, opens };
    },
    async act({ capture, context, opens }, pass) {
      const before = capture.requests.length;
      const openMany = options => Promise.all(Array.from({ length: opens }, () => context.hydrateDeferredNonAlbumTracks(options)));
      for (const scope of [{ selected_artist: 'Agalloch' }, { surface_request: 'albums' }]) {
        context.state.view = { ...scope, non_album_tracks: [], non_album_tracks_deferred: true };
        await openMany();
        await openMany();
        await openMany({ libraryWide: true });
        await openMany({ libraryWide: true });
      }
      const requests = capture.urls().slice(before);
      const urls = requests.map(url => new URL(url, 'http://localhost'));
      // Artist and library-wide Loose Tracks have their own endpoint (owner PERF-1);
      // only the root gallery's own loose tracks still ride on /view-data. The library-wide list is the same for
      // both views, so the second view (and a second pass) shows the one already read (COLL-SEARCH-CLEAR-01).
      assert.deepEqual(urls.map(url => [url.pathname, url.searchParams.get('artist')]), [
        ['/library/loose-tracks', 'Agalloch'], ...(pass === 1 ? [['/library/loose-tracks', null]] : []),
        ['/view-data', null],
      ]);
      const viewData = urls.filter(url => url.pathname === '/view-data');
      assert.ok(viewData.every(url => url.searchParams.get('include_non_album') === '1' && url.searchParams.get('omit_sidebar') === '1'));
      return { requests };
    },
    // Owner 2026-12-07: cover lookups moved the inventory revision several times a second, and the open Loose
    // Tracks page read every loose track again on each move. Only the Loose Tracks revision may ask again.
    async unrelatedChange({ capture, context }, cardinality) {
      const before = capture.requests.length;
      context.getNonAlbumModalElements = () => ({ overlay: { hidden: false } });
      context.rerenderOpenLibraryNonAlbumModal = () => {};
      context.state.ui.nonAlbumLibraryWide = true;
      for (const collection of ['', 'Night']) {
        context.state.ui.nonAlbumCollectionName = collection;
        for (let move = 0; move < cardinality; move += 1) {
          context.state.status = { ...context.state.status, inventory_mutation_revision: 1000 + move };
          context.syncOpenLooseTracksToInventory();
        }
        await new Promise(resolve => setImmediate(resolve));
      }
      return { requests: capture.urls().slice(before) };
    },
  });
});

// FTC-TAGS-051 (run 51003377001): a search sent before the first status poll asks for its loose tracks with no
// revision. When that poll then named the Loose Tracks revision, the search's scope key moved, the loader went back
// to "Searching", and nothing asked again. The probe answer names its revision, and the poll that follows it asks
// nothing when it names that revision and once when it names a newer one.
function loadLooseSearchBeforeFirstStatus({ tracks = [] } = {}) {
  const { context } = loadHelper();
  context.URL = URL;
  context.URLSearchParams = URLSearchParams;
  context.updateGalleryMainControls = () => {};
  context.renderLibraryLoader = () => {};
  const session = { revision: 'loose.1' };
  const capture = createRequestCapture(() => jsonResponse({ library_non_album_tracks: tracks, loose_tracks_revision: session.revision,
    ...(session.deferred ? { non_album_tracks_deferred: true } : {}) }));
  context.fetch = capture.fetch;
  context.state.status = {};
  context.state.view = { surface_request: 'albums', query: 'No Such Song', selected_artist: '' };
  return { capture, context, session };
}

async function pollLooseTracksRevision(context, revision) {
  context.state.status = { ...context.state.status, loose_tracks_revision: revision };
  // applyStatusPayload's Loose Tracks hooks, in its order.
  context.syncOpenLooseTracksToInventory();
  context.syncLooseTracksSearchToStatus?.();
  await new Promise(resolve => setImmediate(resolve));
}

test('request capture: a search probed before the first status asks nothing when that status names its revision', async () => {
  const { capture, context } = loadLooseSearchBeforeFirstStatus();
  await context.hydrateDeferredNonAlbumTracks({ libraryWide: true });
  assert.equal(new URL(capture.urls()[0], 'http://localhost').searchParams.has('loose_revision'), false);
  assert.equal(context.isLibraryLooseTracksSearchPending(), false, 'the empty probe settles the search');
  for (let poll = 0; poll < 3; poll += 1) await pollLooseTracksRevision(context, 'loose.1');
  assert.equal(context.isLibraryLooseTracksSearchPending(), false, 'the poll names the revision the probe answered for');
  assert.equal(capture.requests.length, 1, 'nothing is asked again');
  assertInteractionRequests('js:runtime/modal-and-overlay-helpers.js#fetchNonAlbumPayload', capture.urls());
});

test('request capture: a search probed before the first status asks once when that status names a newer revision', async () => {
  const { capture, context, session } = loadLooseSearchBeforeFirstStatus();
  await context.hydrateDeferredNonAlbumTracks({ libraryWide: true });
  session.revision = 'loose.2';
  for (let poll = 0; poll < 3; poll += 1) await pollLooseTracksRevision(context, 'loose.2');
  assert.deepEqual(capture.urls().slice(1).map(url => new URL(url, 'http://localhost').searchParams.get('loose_revision')),
    ['loose.2'], 'one read for the newer revision, none for the polls after it');
  assert.equal(context.isLibraryLooseTracksSearchPending(), false, 'that read settles the search again');
  assertInteractionRequests('js:runtime/modal-and-overlay-helpers.js#fetchNonAlbumPayload', capture.urls());
});

// Item 29: a search whose loose match opened Loose Tracks, with that page then closed by the user, went back to
// "Searching" once the list's revision moved, with nothing asking. The poll asks once, and the answer never opens
// the page again for the same search.
test('request capture: a matched search whose page was closed asks once for a newer revision and stays closed', async () => {
  const match = { path: 'D:/Music/Loose/needle.flac', title: 'Needle song', artist: 'Loose Artist' };
  const { capture, context, session } = loadLooseSearchBeforeFirstStatus({ tracks: [match] });
  const opened = [];
  context.openLooseTracksPage = () => opened.push(context.state.status.loose_tracks_revision);
  context.revealLooseTracksSearchMatch = () => Promise.resolve();
  context.state.view.album_count = 0;
  context.state.view.artist_groups = [];
  context.state.ui.looseOnlySearchSubmittedQuery = 'No Such Song';
  context.state.status = { loose_tracks_revision: 'loose.1' };
  await context.hydrateDeferredNonAlbumTracks({ libraryWide: true });
  assert.equal(context.isLibraryLooseTracksSearchPending(), false, 'the match settles the search');
  assert.deepEqual(opened, ['loose.1'], 'the loose-only match opens Loose Tracks once');
  // The user closes the page (no open overlay here); the list's revision then moves.
  session.revision = 'loose.2';
  for (let poll = 0; poll < 3; poll += 1) await pollLooseTracksRevision(context, 'loose.2');
  assert.equal(context.isLibraryLooseTracksSearchPending(), false, 'the newer revision is asked and settles again');
  assert.deepEqual(capture.urls().slice(1).map(url => new URL(url, 'http://localhost').searchParams.get('loose_revision')),
    ['loose.2'], 'one read for the newer revision, none for the polls after it');
  assert.deepEqual(opened, ['loose.1'], 'the page the user closed is not opened again');
  assertInteractionRequests('js:runtime/modal-and-overlay-helpers.js#fetchNonAlbumPayload', capture.urls());
});

// A status poll during the bounded wait for a store that is being prepared again leaves the ask to the armed retry:
// an ask of its own would start the wait again, and "Searching" would never run out.
test('status polls during a search\'s bounded wait send nothing, so the wait still runs out', async () => {
  const { capture, context, session } = loadLooseSearchBeforeFirstStatus();
  const timers = new Map();
  let nextTimer = 0;
  context.scheduleBrowserTimeout = (callback) => { timers.set(nextTimer += 1, callback); return nextTimer; };
  context.clearBrowserTimeout = id => timers.delete(id);
  await context.hydrateDeferredNonAlbumTracks({ libraryWide: true });
  session.deferred = true;
  await pollLooseTracksRevision(context, 'loose.2');
  assert.equal(capture.requests.length, 2, 'the newer revision is asked once');
  let retries = 0;
  while (timers.size && retries < 50) {
    await pollLooseTracksRevision(context, 'loose.2');
    assert.equal(capture.requests.length, 2 + retries, 'the poll leaves the ask to the armed retry');
    const [id, retry] = timers.entries().next().value;
    timers.delete(id);
    await retry();
    retries += 1;
  }
  assert.equal(retries, 8);
  assert.equal(context.isLibraryLooseTracksSearchPending(), false, 'the wait ran out: the search no longer says "Searching"');
});

// A server that keeps answering "deferred": every armed retry is fired in turn, as the browser would.
function loadDeferredNonAlbumPage(albums = 0, counter = null) {
  const { context } = loadHelper();
  const live = new Map();
  const delays = [];
  let nextTimer = 0;
  let maxLive = 0;
  context.URL = URL;
  context.updateGalleryMainControls = () => {};
  context.scheduleBrowserTimeout = (callback, delay) => {
    nextTimer += 1;
    live.set(nextTimer, callback);
    delays.push(delay);
    maxLive = Math.max(maxLive, live.size);
    return nextTimer;
  };
  context.clearBrowserTimeout = (id) => { live.delete(id); };
  context.state.status = { inventory_mutation_revision: 7, loose_tracks_revision: '5.7' };
  const library = Array.from({ length: albums }, (_value, index) => ({ key: `album-${index}` }));
  context.state.albums = counter ? require('../helpers/bounded-interaction-counter').countedCollection(library, counter) : library;
  context.state.view = {
    selected_artist: 'Agalloch', visible_library_categories: ['main_library'],
    non_album_tracks: [], non_album_tracks_deferred: true, artist_groups: context.state.albums,
  };
  const requests = [];
  context.fetch = async (url) => {
    requests.push(String(url));
    counter?.count('requests');
    return { ok: true, status: 200, json: async () => ({
      non_album_track_count: 0, non_album_tracks_deferred: true, library_non_album_tracks: [],
    }) };
  };
  const fireAll = async () => {
    for (let fired = 0; live.size && fired < 100; fired += 1) {
      const [id, callback] = live.entries().next().value;
      live.delete(id);
      await callback();
    }
  };
  return { context, live, delays, requests, fireAll, maxLive: () => maxLive };
}

for (const kind of ['artist availability', 'library Loose Tracks']) {
  test(`a ${kind} that stays deferred backs off from 250 ms to 2 s and stops after a bounded number of retries`, async () => {
    const page = loadDeferredNonAlbumPage();
    const hydrate = kind === 'artist availability'
      ? () => page.context.hydrateArtistNonAlbumAvailability()
      : () => page.context.hydrateLibraryNonAlbumTracks({ resolveLibrary: true });
    await hydrate();
    await page.fireAll();

    assert.deepEqual(page.delays, [250, 500, 1000, 2000, 2000, 2000, 2000, 2000]);
    assert.equal(page.requests.length, 9, 'the first ask and eight retries');
    assert.equal(page.live.size, 0, 'no retry stays armed once the wait runs out');
    assert.equal(page.maxLive(), 1);
  });

  test(`leaving a ${kind} that is still deferred cancels its retry`, async () => {
    const page = loadDeferredNonAlbumPage();
    const hydrate = kind === 'artist availability'
      ? () => page.context.hydrateArtistNonAlbumAvailability()
      : () => page.context.hydrateLibraryNonAlbumTracks({ resolveLibrary: true });
    await hydrate();
    assert.equal(page.live.size, 1);
    page.context.state.view = { ...page.context.state.view, selected_artist: '', gallery_scope: 'new_arrivals' };
    page.context.cancelDeferredNonAlbumRetries();

    assert.equal(page.live.size, 0, 'leaving the view leaves no retry armed');
    await page.fireAll();
    assert.equal(page.requests.length, 1);
  });
}

// Owner (relayed 2026-11-22): "If at least one loose tracks is already indexed let that page show it".
test('library Loose Tracks shows the rows already stored, keeps asking with the same back-off, then settles on the full list', async () => {
  const page = loadDeferredNonAlbumPage();
  const partial = [{ path: 'D:/Music/One.flac', title: 'One' }];
  const full = [...partial, { path: 'D:/Music/Two.flac', title: 'Two' }];
  const answers = [
    { library_non_album_tracks: partial, non_album_tracks_deferred: false, non_album_tracks_partial: true },
    { library_non_album_tracks: full, non_album_tracks_deferred: false, non_album_tracks_partial: true },
    { library_non_album_tracks: full, non_album_tracks_deferred: false },
  ];
  page.context.fetch = async (url) => {
    page.requests.push(String(url));
    const payload = answers.shift();
    return { ok: true, status: 200, json: async () => payload };
  };
  const rendered = [];
  page.context.rerenderOpenLibraryNonAlbumModal = () => rendered.push(
    page.context.getVisibleNonAlbumTracks({ libraryWide: true }).map(track => track.title),
  );
  page.context.state.view.selected_artist = '';

  await page.context.hydrateLibraryNonAlbumTracks({ resolveLibrary: true });

  assert.deepEqual(page.context.getVisibleNonAlbumTracks({ libraryWide: true }).map(track => track.title), ['One'],
    'the rows stored so far are shown');
  assert.equal(page.context.hasPartialLibraryNonAlbumTracks(), true);
  assert.equal(page.context.hasHydratedLibraryNonAlbumTracks(), false, 'still asking for more');
  assert.equal(page.live.size, 1, 'one retry armed, on the same back-off');
  await page.fireAll();

  assert.deepEqual(page.delays, [250, 500], 'the existing bounded back-off');
  assert.equal(page.requests.length, 3);
  assert.deepEqual(rendered, [['One'], ['One', 'Two'], ['One', 'Two']], 'each answer repaints the open page');
  assert.equal(page.context.hasPartialLibraryNonAlbumTracks(), false, 'the ready list is no longer partial');
  assert.equal(page.context.hasHydratedLibraryNonAlbumTracks(), true);
  assert.equal(page.live.size, 0, 'no retry once the store is ready');
});

// Owner (sandbox2, 2026-11-25): Loose Tracks stayed on its loading rows after a page reload. The list was asked
// for before the library's inventory revision was known; the revision then arrived during the request, so the
// answer belonged to an older scope and was dropped with nothing asking again.
test('library Loose Tracks asks again when its scope changes during the request, and shows the answer', async () => {
  const page = loadDeferredNonAlbumPage();
  const tracks = [{ path: 'D:/Music/One.flac', title: 'One' }];
  page.context.state.status = {};
  page.context.state.view.selected_artist = '';
  page.context.fetch = async (url) => {
    page.requests.push(String(url));
    // The status poll lands while the first request is in flight.
    page.context.state.status = { inventory_mutation_revision: 10575, loose_tracks_revision: '5.10575' };
    return { ok: true, status: 200, json: async () => ({ library_non_album_tracks: tracks }) };
  };
  const rendered = [];
  page.context.rerenderOpenLibraryNonAlbumModal = () => rendered.push(
    page.context.getVisibleNonAlbumTracks({ libraryWide: true }).map(track => track.title),
  );

  const result = await page.context.hydrateLibraryNonAlbumTracks({ resolveLibrary: true });

  assert.deepEqual(page.requests.map(url => new URL(url, 'http://localhost').searchParams.get('loose_revision')),
    [null, '5.10575'], 'one more request, for the scope now current');
  assert.deepEqual(result.map(track => track.title), ['One']);
  assert.equal(page.context.hasHydratedLibraryNonAlbumTracks(), true);
  assert.deepEqual(rendered, [['One']], 'the open page shows the list');
  assert.equal(page.live.size, 0, 'no retry left armed');
});

// Owner COLL-SEARCH-CLEAR-01 (2026-12-05, "Not quite"): clearing a search on Loose Tracks showed placeholder rows for
// the seconds the whole list took to be read again. The list read before the search is kept and shown at once.
test('clearing a search shows the library Loose Tracks read before it at once, and asks again once the library changed', async () => {
  const page = loadDeferredNonAlbumPage();
  const one = { path: 'D:/Music/One.flac', title: 'One' };
  const two = { path: 'D:/Music/Two.flac', title: 'Two' };
  page.context.state.view.selected_artist = '';
  page.context.fetch = async (url) => {
    page.requests.push(String(url));
    const query = new URL(url, 'http://localhost').searchParams.get('q');
    return { ok: true, status: 200, json: async () => ({ library_non_album_tracks: query ? [two] : [one, two] }) };
  };
  const rendered = [];
  page.context.rerenderOpenLibraryNonAlbumModal = () => rendered.push(
    page.context.getVisibleNonAlbumTracks({ libraryWide: true }).map(track => track.title),
  );
  const titles = () => page.context.getVisibleNonAlbumTracks({ libraryWide: true }).map(track => track.title);

  await page.context.hydrateLibraryNonAlbumTracks({ resolveLibrary: true });
  page.context.state.view.query = 'two';
  await page.context.hydrateLibraryNonAlbumTracks({ resolveLibrary: true });
  assert.deepEqual(titles(), ['Two']);
  assert.equal(page.requests.length, 2);

  page.context.state.view.query = '';
  const cleared = page.context.hydrateLibraryNonAlbumTracks({ resolveLibrary: true });
  assert.deepEqual(rendered.at(-1), ['One', 'Two'], 'the open page shows every row before any answer');
  assert.deepEqual((await cleared).map(track => track.title), ['One', 'Two']);
  assert.equal(page.requests.length, 2, 'nothing is asked again');
  assert.equal(page.context.hasHydratedLibraryNonAlbumTracks(), true);

  // A change of the Loose Tracks list moves its own revision: the kept list is no longer current.
  page.context.state.view.query = 'two';
  await page.context.hydrateLibraryNonAlbumTracks({ resolveLibrary: true });
  page.context.state.status = { inventory_mutation_revision: 8, loose_tracks_revision: '5.8' };
  page.context.state.view.query = '';
  await page.context.hydrateLibraryNonAlbumTracks({ resolveLibrary: true });
  assert.deepEqual(page.requests.map(url => [new URL(url, 'http://localhost').searchParams.get('q'),
    new URL(url, 'http://localhost').searchParams.get('loose_revision')]),
  [[null, '5.7'], ['two', '5.7'], ['two', '5.7'], [null, '5.8']]);
});

test('a tag edit made under a search drops the kept unsearched Loose Tracks list', async () => {
  const page = loadDeferredNonAlbumPage();
  const one = { path: 'D:/Music/One.flac', title: 'One' };
  page.context.state.view.selected_artist = '';
  page.context.fetch = async (url) => {
    page.requests.push(String(url));
    return { ok: true, status: 200, json: async () => ({ library_non_album_tracks: [one] }) };
  };
  page.context.rerenderOpenLibraryNonAlbumModal = () => {};
  await page.context.hydrateLibraryNonAlbumTracks({ resolveLibrary: true });
  page.context.state.view.query = 'one';
  await page.context.hydrateLibraryNonAlbumTracks({ resolveLibrary: true });
  assert.equal(page.context.replaceCurrentLibraryLooseTracks([{ ...one, title: 'Edited' }]), true);
  page.context.state.view.query = '';
  await page.context.hydrateLibraryNonAlbumTracks({ resolveLibrary: true });
  assert.equal(page.requests.length, 3, 'the whole list is read again after the edit');
});

// FTC-SEARCH-NAV-034 (hosted runs 46200524770, 46215531337): the artist's loose tracks were asked for with the
// page's stale inventory revision 0; the status poll raised it to 1 during the request, so the answer was dropped
// with nothing asking again and the artist stayed deferred.
test('artist loose tracks and their availability ask again when the inventory revision changes during the request', async () => {
  const { context } = loadHelper();
  const requests = [];
  context.URL = URL;
  context.updateGalleryMainControls = () => {};
  context.state.status = { inventory_mutation_revision: 0 };
  context.state.view = { selected_artist: 'Watcher Artist', non_album_tracks: [], non_album_tracks_deferred: true };
  context.fetch = async (url) => {
    requests.push(new URL(url, 'http://localhost'));
    // The status poll lands while the request is in flight.
    context.state.status = { inventory_mutation_revision: 1 };
    return {
      ok: true,
      status: 200,
      json: async () => ({ non_album_tracks: [], non_album_tracks_deferred: false, non_album_track_count: 0 }),
    };
  };

  assert.deepEqual(Array.from(await context.hydrateDeferredNonAlbumTracks()), []);
  assert.deepEqual(requests.map(url => url.searchParams.get('inventory_revision')), ['0', '1']);
  assert.equal(context.state.view.non_album_tracks_deferred, false);

  requests.length = 0;
  context.state.status = { inventory_mutation_revision: 0 };
  assert.equal(await context.hydrateArtistNonAlbumAvailability(), 0);
  assert.deepEqual(requests.map(url => url.searchParams.get('inventory_revision')), ['0', '1']);
  assert.equal(context.hasHydratedArtistNonAlbumAvailability(), true);
});

// Owner approved (2026-11-22): when the bounded wait runs out with no stored row, the page says so.
test('a Loose Tracks page with no stored row says it is still being prepared once the bounded wait runs out', async () => {
  const { context } = loadHelper();
  loadLooseTracksHeaderOwners(context);
  const overlay = new FakeElement('non-album-modal');
  const header = new FakeElement('non-album-modal-header');
  const table = new FakeElement('non-album-modal-table');
  overlay.addEventListener = () => {};
  overlay.querySelector = () => null;
  overlay.classList.toggle = () => {};
  context.document.querySelectorAll = () => [];
  context.document.addEventListener = () => {};
  context.document.removeEventListener = () => {};
  context.document.body.appendChild(overlay);
  context.document.body.appendChild(header);
  context.document.body.appendChild(table);
  context.buildLooseTracksHeaderActionsHtml = () => '';
  context.URL = URL;
  context.updateGalleryMainControls = () => {};
  const live = new Map();
  let nextTimer = 0;
  context.scheduleBrowserTimeout = (callback) => { nextTimer += 1; live.set(nextTimer, callback); return nextTimer; };
  context.window = {}; // the loading table asks window.AlbumHavenCapabilities whether paths may show
  context.clearBrowserTimeout = (id) => { live.delete(id); };
  context.state.view = { library_non_album_tracks: [] };
  context.state.ui = {};
  const requests = [];
  context.fetch = async (url) => {
    requests.push(String(url));
    return { ok: true, status: 200, json: async () => ({ library_non_album_tracks: [], non_album_tracks_deferred: true }) };
  };
  const text = 'Loose tracks are still being prepared. Open Loose Tracks again in a moment.';
  const settle = async () => { for (let turn = 0; turn < 20; turn += 1) await Promise.resolve(); };

  context.openNonAlbumModal({ libraryWide: true });
  await settle();
  assert.equal(table.innerHTML.includes(text), false, 'loading while the wait lasts');
  for (let fired = 0; live.size && fired < 50; fired += 1) {
    const [id, callback] = live.entries().next().value;
    live.delete(id);
    await callback();
    await settle();
  }

  assert.equal(requests.length, 9, 'the first ask and eight retries');
  assert.equal(table.innerHTML.split(text).length - 1, 1, 'the exact text, once');
  assert.equal(live.size, 0, 'nothing is asked after the wait ran out');
});

// Owner approved note A (2026-11-22): "Still indexing loose tracks, so more may appear."
test('a partial Loose Tracks page notes under the table that more may appear, and a ready one does not', () => {
  const { context } = loadHelper();
  loadLooseTracksHeaderOwners(context);
  const overlay = new FakeElement('non-album-modal');
  const header = new FakeElement('non-album-modal-header');
  const table = new FakeElement('non-album-modal-table');
  overlay.addEventListener = () => {};
  overlay.querySelector = () => null;
  overlay.classList.toggle = () => {};
  context.document.querySelectorAll = () => [];
  context.document.addEventListener = () => {};
  context.document.removeEventListener = () => {};
  context.document.body.appendChild(overlay);
  context.document.body.appendChild(header);
  context.document.body.appendChild(table);
  context.buildLooseTracksHeaderActionsHtml = () => '';
  context.URL = URL;
  context.state.ui = {};
  const note = 'Still indexing loose tracks, so more may appear.';
  const tracks = [{ path: 'D:/Music/Loose.flac', title: 'Loose', artist: 'Artist', duration_seconds: 60 }];

  context.state.view = { library_non_album_tracks: tracks };
  context.state.view.library_non_album_tracks_partial_scope = context.getLibraryNonAlbumScopeKey();
  context.fetch = () => new Promise(() => {}); // a partial page with no armed retry asks once more
  context.openNonAlbumModal({ libraryWide: true });
  assert.match(table.innerHTML, /Loose/);
  assert.equal(table.innerHTML.split(note).length - 1, 1, 'the exact note, once, under the table');
  assert.ok(table.innerHTML.indexOf(note) > table.innerHTML.indexOf('Loose'), 'below the rows');

  context.state.view = { library_non_album_tracks: tracks };
  context.state.view.library_non_album_tracks_hydrated_scope = context.getLibraryNonAlbumScopeKey();
  context.openNonAlbumModal({ libraryWide: true });
  assert.match(table.innerHTML, /Loose/);
  assert.equal(table.innerHTML.includes(note), false, 'no note once the list is ready');
});

test('a Loose Tracks page that is still preparing does not ask again until its retry fires', async () => {
  // Reopening the page after a deferred answer used to ask the server again at once, every answer.
  const { context } = loadHelper();
  loadLooseTracksHeaderOwners(context);
  const overlay = new FakeElement('non-album-modal');
  const header = new FakeElement('non-album-modal-header');
  const table = new FakeElement('non-album-modal-table');
  overlay.addEventListener = () => {};
  overlay.querySelector = () => null;
  overlay.classList.toggle = () => {};
  context.document.querySelectorAll = () => [];
  context.document.addEventListener = () => {};
  context.document.removeEventListener = () => {};
  context.document.body.appendChild(overlay);
  context.document.body.appendChild(header);
  context.document.body.appendChild(table);
  context.buildLooseTracksHeaderActionsHtml = () => '';
  context.URL = URL;
  context.updateGalleryMainControls = () => {};
  context.scheduleBrowserTimeout = () => 1;
  context.window = {}; // the loading table asks window.AlbumHavenCapabilities whether paths may show
  context.clearBrowserTimeout = () => {};
  context.state.view = { library_non_album_tracks: [] };
  context.state.ui = {};
  const requests = [];
  context.fetch = async (url) => {
    requests.push(String(url));
    return { ok: true, status: 200, json: async () => ({ library_non_album_tracks: [], non_album_tracks_deferred: true }) };
  };

  context.openNonAlbumModal({ libraryWide: true });
  for (let turn = 0; turn < 20; turn += 1) await Promise.resolve();

  assert.equal(requests.length, 1, 'one ask; the armed retry asks again later');
  assert.match(table.innerHTML, /utility-loading|Loading|loading/i);
});

test('bounded interaction: an artist availability pass sends one request, keeps one retry and stops at the same bound at any library size', async () => {
  const { createInteractionCounter, measureScalePair } = require('../helpers/bounded-interaction-counter');
  const episode = async (albums) => {
    const counter = createInteractionCounter();
    const page = loadDeferredNonAlbumPage(albums, counter);
    return counter.measure(async () => {
      // Two asks for the same artist while the first is in flight share one request.
      await Promise.all([page.context.hydrateArtistNonAlbumAvailability(), page.context.hydrateArtistNonAlbumAvailability()]);
      await page.fireAll();
      counter.count('timers', page.maxLive());
      assert.equal(page.live.size, 0, 'no retry stays armed');
    });
  };
  await measureScalePair({
    id: 'js:runtime/modal-and-overlay-helpers.js#hydrateArtistNonAlbumAvailability',
    small: 20,
    large: 14000,
    run: episode,
    budgets: { requests: 9, timers: 1, itemsVisited: 0 },
    growth: { metric: 'requests', largeMinusSmallMax: 0 },
  });
});

// FTC-GALLERY-NAV-032: a right-click near the bottom edge opened the menu under the persistent player,
// which then took the click meant for "Scroll to this artist".
function loadHelperWithPointerMenuGeometry() {
  const loaded = loadHelper();
  const { context } = loaded;
  const menuSize = { width: 200, height: 44 };
  const createElement = context.document.createElement;
  context.document.createElement = (tagName) => {
    const element = createElement(tagName);
    element.getBoundingClientRect = () => {
      const left = Number.parseFloat(element.style.left) || 0;
      const top = Number.parseFloat(element.style.top) || 0;
      return element.hidden
        ? { left: 0, top: 0, right: 0, bottom: 0, width: 0, height: 0 }
        : { left, top, right: left + menuSize.width, bottom: top + menuSize.height, ...menuSize };
    };
    return element;
  };
  const playerRect = { left: 0, top: 880, right: 1440, bottom: 960, width: 1440, height: 80 };
  const player = { getBoundingClientRect: () => playerRect };
  context.document.querySelector = selector => (
    selector === '[data-shell-slot="bottom_player"]' ? player : null
  );
  context.window = { innerWidth: 1440, innerHeight: 960 };
  context.getAvailableAlbumMoveActions = () => [];
  context.getAlbumMoveActionLabel = () => '';
  return { ...loaded, playerRect, menuSize };
}

function assertMenuClearOfPlayer(menu, playerRect, viewport) {
  const rect = menu.getBoundingClientRect();
  assert.ok(rect.bottom <= playerRect.top, `menu bottom ${rect.bottom} reaches the player at ${playerRect.top}`);
  assert.ok(rect.top >= 0 && rect.left >= 0, `menu starts on screen (${rect.left}, ${rect.top})`);
  assert.ok(rect.right <= viewport.innerWidth, `menu right ${rect.right} stays on screen`);
}

test('pointer menus near the bottom edge stay above the player bar', () => {
  const { context, playerRect } = loadHelperWithPointerMenuGeometry();

  context.showArtistTreeContextMenu(120, 863.5, 'Synthetic Artist');
  const treeMenu = context.document.getElementById('artist-tree-context-menu');
  assertMenuClearOfPlayer(treeMenu, playerRect, context.window);
  assert.equal(treeMenu.dataset.artist, 'Synthetic Artist');

  context.showAlbumCardContextMenu(1400, 870, { key: 'synthetic::album', name: 'Synthetic Album' });
  const albumMenu = context.document.getElementById('album-card-context-menu');
  assertMenuClearOfPlayer(albumMenu, playerRect, context.window);
});

test('an open pointer menu that gains entries moves up by what no longer fits above the player bar, and only then', () => {
  const { context, playerRect, menuSize } = loadHelperWithPointerMenuGeometry();
  context.showAlbumCardContextMenu(300, 820, { key: 'synthetic::album', name: 'Synthetic Album' });
  const menu = context.document.getElementById('album-card-context-menu');
  assert.equal(menu.style.top, '820px');
  menuSize.height = 120;
  context.refitPointerMenu(menu);
  assertMenuClearOfPlayer(menu, playerRect, context.window);
  assert.equal(menu.getBoundingClientRect().bottom, playerRect.top - 8);
  assert.equal(menu.style.left, '300px');

  menuSize.height = 44;
  context.showAlbumCardContextMenu(300, 300, { key: 'synthetic::album', name: 'Synthetic Album' });
  menuSize.height = 120;
  context.refitPointerMenu(menu);
  assert.equal(menu.style.top, '300px');
});

test('pointer menus with room below keep opening at the pointer', () => {
  const { context } = loadHelperWithPointerMenuGeometry();
  context.showArtistTreeContextMenu(120, 300, 'Synthetic Artist');
  const menu = context.document.getElementById('artist-tree-context-menu');
  assert.equal(menu.style.left, '120px');
  assert.equal(menu.style.top, '300px');
});

function openLooseTracksFixture() {
  const { context, flushAnimationFrame } = loadHelper();
  loadLooseTracksHeaderOwners(context);
  const overlay = new FakeElement('non-album-modal');
  const header = new FakeElement('non-album-modal-header');
  const table = new FakeElement('non-album-modal-table');
  overlay.addEventListener = () => {};
  overlay.querySelector = () => null;
  overlay.classList.toggle = () => {};
  context.document.querySelectorAll = () => [];
  context.document.addEventListener = () => {};
  context.document.removeEventListener = () => {};
  for (const element of [overlay, header, table]) context.document.body.appendChild(element);
  context.buildLooseTracksHeaderActionsHtml = () => '';
  context.URL = URL;
  context.window = {};
  context.scheduleBrowserTimeout = () => 1;
  context.clearBrowserTimeout = () => {};
  context.state.ui = {};
  return { context, overlay, table, flushAnimationFrame };
}

// Owner bug (2026-11-25): Loose Tracks showed "!" on tracks Problematic Files does not list, hovering said only
// "Open this track in Problematic Files". The server now sends the flag and reasons from the listing itself.
test('a listed loose track names its Problematic Files reasons in the hover and an unlisted one has no "!"', () => {
  const { context, table } = openLooseTracksFixture();
  context.state.view = { library_non_album_tracks: [
    { path: 'D:/Music/Listed.flac', title: 'Listed', duration_seconds: 60, is_problematic: true,
      problem_reasons: ['Missing artist'] },
    { path: 'D:/Music/Goose.mp3', title: 'Goose', duration_seconds: 60, exception_type: 'Non-album rarity',
      is_problematic: false },
  ] };
  context.state.view.library_non_album_tracks_hydrated_scope = context.getLibraryNonAlbumScopeKey();

  context.openNonAlbumModal({ libraryWide: true });

  assert.equal(table.innerHTML.split('data-open-track-problematic="1"').length - 1, 1, 'one "!" only');
  assert.match(table.innerHTML,
    /data-track-path="D:\/Music\/Listed\.flac" title="Missing artist\. Open this track in Problematic Files"/);
});

test('the one-time Loose Tracks build shows "Preparing Loose Tracks… N%" from status and asks once when done', async () => {
  const { context, overlay, table } = openLooseTracksFixture();
  context.state.view = { library_non_album_tracks: [] };
  context.state.status = { loose_tracks_preparation: { percent: 42 } };
  const requests = [];
  context.fetch = async (url) => {
    requests.push(String(url));
    return { ok: true, status: 200, json: async () => ({ library_non_album_tracks: [], non_album_tracks_deferred: true }) };
  };

  context.openNonAlbumModal({ libraryWide: true });
  for (let turn = 0; turn < 20; turn += 1) await Promise.resolve();
  assert.ok(table.innerHTML.startsWith('<div class="utility-empty-state compact" data-loose-tracks-preparation-note>Preparing Loose Tracks… 42%</div>'),
    'the note leads the page while the build runs');
  assert.equal(requests.length, 1);

  // A status poll moves the note in place, without another request.
  const noteHtml = () => table.innerHTML.match(/<div[^>]*data-loose-tracks-preparation-note>[^<]*<\/div>/)?.[0];
  table.querySelector = (selector) => selector === '[data-loose-tracks-preparation-note]' && noteHtml() ? {
    set outerHTML(html) { table.innerHTML = table.innerHTML.replace(noteHtml(), html); },
    remove() { table.innerHTML = table.innerHTML.replace(noteHtml(), ''); },
  } : null;
  table.insertAdjacentHTML = (where, html) => { table.innerHTML = where === 'afterbegin' ? html + table.innerHTML : table.innerHTML + html; };
  overlay.hidden = false;
  context.state.status = { loose_tracks_preparation: { percent: 87 } };
  context.syncLooseTracksPreparationNote();
  assert.match(table.innerHTML, /Preparing Loose Tracks… 87%/);
  assert.equal(table.innerHTML.includes('42%'), false);
  assert.equal(requests.length, 1, 'progress costs no request of its own');

  // Done: the note goes and the page asks once for the finished list.
  context.state.status = { loose_tracks_preparation: null };
  context.syncLooseTracksPreparationNote();
  for (let turn = 0; turn < 20; turn += 1) await Promise.resolve();
  assert.equal(table.innerHTML.includes('Preparing Loose Tracks'), false, 'no note once the build is done');
  assert.equal(requests.length, 2, 'the finished build is asked for once');
});

// FTC-LOOSE-SEARCH-001 (owner, 11-29): a search whose only matches are loose tracks opens Loose Tracks by itself.
for (const [label, view, opens] of [
  ['with no album matching opens Loose Tracks once', { album_count: 0, artist_groups: [] }, 1],
  ['with albums matching leaves Loose Tracks closed', { album_count: 1, artist_groups: [{ albums: [{ key: 'a' }] }] }, 0],
]) {
  test(`a search whose loose tracks match ${label}`, async () => {
    const page = loadDeferredNonAlbumPage();
    const tracks = [{ path: 'D:/Music/Eva.flac', title: 'Eva' }];
    page.context.fetch = async () => ({ ok: true, status: 200, json: async () => ({ library_non_album_tracks: tracks }) });
    page.context.buildApiUrl = (current) => `/view-data?q=${encodeURIComponent(current.query || '')}`;
    page.context.state.view = { ...page.context.state.view, selected_artist: '', query: 'Eva', ...view };
    page.context.state.ui.looseOnlySearchSubmittedQuery = 'Eva';
    const opened = [];
    page.context.openNonAlbumModal = (options) => opened.push(options);
    page.context.scheduleBrowserAnimationFrame = () => 0;

    await page.context.hydrateLibraryNonAlbumTracks();
    page.context.state.view.library_non_album_tracks_hydrated_scope = '';
    await page.context.hydrateLibraryNonAlbumTracks();

    assert.equal(opened.length, opens);
    // It opens as the library navigation's All Loose Tracks page (openLooseTracksPage).
    if (opens) assert.deepEqual(JSON.parse(JSON.stringify(opened[0])), { libraryWide: true, collectionName: '', navigationSource: 'library-tree' });
  });
}

test('a search that showed albums opens nothing when a save leaves it only loose tracks', async () => {
  const page = loadDeferredNonAlbumPage();
  const tracks = [{ path: 'D:/Music/Eva.flac', title: 'Eva' }];
  let answer = [];
  page.context.fetch = async () => ({ ok: true, status: 200, json: async () => ({ library_non_album_tracks: answer }) });
  page.context.buildApiUrl = (current) => `/view-data?q=${encodeURIComponent(current.query || '')}`;
  page.context.state.view = {
    ...page.context.state.view, selected_artist: '', query: 'Eva', album_count: 1, artist_groups: [{ albums: [{ key: 'a' }] }],
  };
  page.context.state.ui.looseOnlySearchSubmittedQuery = 'Eva';
  const opened = [];
  page.context.openNonAlbumModal = (options) => opened.push(options);
  page.context.scheduleBrowserAnimationFrame = () => 0;

  await page.context.hydrateLibraryNonAlbumTracks();
  // The save turned the album's tracks loose: the same search now finds only them.
  answer = tracks;
  Object.assign(page.context.state.view, { album_count: 0, artist_groups: [] });
  delete page.context.state.view.library_non_album_search_probe_scope;
  page.context.state.view.library_non_album_tracks_hydrated_scope = '';
  await page.context.hydrateLibraryNonAlbumTracks();

  assert.equal(opened.length, 0);
  assert.equal(page.context.state.view.library_non_album_tracks_search_matched, true);
});

// FTC-GALLERY-NAV-042 (owner 2026-11-18): a search only a collection's track matches opens that collection. All Loose
// Tracks neither opens while that choice waits for the catalog nor replaces the collection page it opened.
for (const [label, setup] of [
  ['while the best-collection choice waits for its catalog', (context) => {
    context.state.ui.customCollectionSearchAutoOpenQuery = 'Eva';
  }],
  ['over the collection page that choice opened', (context, overlay) => {
    overlay.hidden = false;
    Object.assign(context.state.ui, { nonAlbumLibraryWide: true, nonAlbumCollectionName: 'Shelf A' });
  }],
]) {
  test(`a loose-only search opens no All Loose Tracks ${label}`, async () => {
    const page = loadDeferredNonAlbumPage();
    const tracks = [{ path: 'D:/Music/Eva.flac', title: 'Eva' }];
    page.context.fetch = async () => ({ ok: true, status: 200, json: async () => ({ library_non_album_tracks: tracks }) });
    page.context.buildApiUrl = (current) => `/view-data?q=${encodeURIComponent(current.query || '')}`;
    page.context.state.view = { ...page.context.state.view, selected_artist: '', query: 'Eva', album_count: 0, artist_groups: [] };
    page.context.state.ui ||= {};
    page.context.state.ui.looseOnlySearchSubmittedQuery = 'Eva';
    const overlay = { hidden: true };
    page.context.getNonAlbumModalElements = () => ({ overlay, table: null });
    page.context.whenNonAlbumRowsRendered = async () => {};
    const opened = [];
    page.context.openNonAlbumModal = (options) => opened.push(options);
    page.context.scheduleBrowserAnimationFrame = () => 0;
    setup(page.context, overlay);

    await page.context.hydrateLibraryNonAlbumTracks();

    // An open page may be repainted in place; All Loose Tracks (no collection) never opens.
    assert.deepEqual(opened.filter((options) => !options.collectionName), []);
  });
}

test('a loose row a save made problematic carries its Problematic Files flag read per track (FTC-NON-ALBUM-013)', async () => {
  const { context } = loadHelper();
  const path = '/music/rarity/queued/02 - Rename Track 2.mp3';
  const other = '/music/rarity/queued/05 - Elsewhere.mp3';
  const requested = [];
  const reopened = [];
  context.URL = URL;
  context.state.view = {
    selected_artist: 'E2E Rarity Artist',
    visible_library_categories: ['main_library'],
    non_album_tracks: [{ path, title: 'Rename Track 2' }, { path: other, title: 'Elsewhere', is_problematic: true }],
  };
  context.state.ui = { nonAlbumLibraryWide: false };
  context.getNonAlbumModalElements = () => ({ overlay: { hidden: false } });
  context.openNonAlbumModal = (options) => reopened.push(options);
  context.fetch = async (url) => {
    requested.push(new URL(url, 'http://localhost'));
    return { ok: true, status: 200, json: async () => ({
      non_album_tracks: [{ path, is_problematic: true, problem_reasons: ['Missing album tag'] }],
    }) };
  };

  assert.equal(await context.refreshLooseTrackProblemFlags([path, other, '/not/loose.mp3']), true);
  assert.equal(requested.length, 1, 'one Loose Tracks read answers every edited row');
  assert.equal(requested[0].pathname, '/library/loose-tracks');
  assert.equal(requested[0].searchParams.get('artist'), 'E2E Rarity Artist');
  assert.equal(context.state.view.non_album_tracks[0].is_problematic, true);
  assert.deepEqual(Array.from(context.state.view.non_album_tracks[0].problem_reasons), ['Missing album tag']);
  assert.equal(context.state.view.non_album_tracks[1].is_problematic, true, 'a row the answer does not list keeps its flag');
  assert.equal(reopened.length, 1);
  assert.equal(reopened[0].libraryWide, false);

  assert.equal(await context.refreshLooseTrackProblemFlags([path]), false, 'an unchanged flag repaints nothing');
  assert.equal(reopened.length, 1);
});

test('an opened Loose Tracks page whose rows came from a gallery payload reads their flags once (FTC-NON-ALBUM-013)', async () => {
  // After a full rescan the gallery refresh replaced the flagged rows with the gallery payload's, which carry no
  // Problematic Files flag, and the page opened with no "!". Rows without the flag read it; flagged rows do not.
  const { context } = loadHelper();
  const blank = '/music/rarity/queued/02 - Rename Track 2.mp3';
  const flagged = '/music/rarity/queued/05 - Elsewhere.mp3';
  const requested = [];
  const reopened = [];
  context.URL = URL;
  context.state.view = {
    selected_artist: 'E2E Rarity Artist',
    visible_library_categories: ['main_library'],
    non_album_tracks: [{ path: blank, title: 'Rename Track 2' }, { path: flagged, title: 'Elsewhere', is_problematic: false }],
  };
  context.state.ui = { nonAlbumLibraryWide: false };
  context.getNonAlbumModalElements = () => ({ overlay: { hidden: false } });
  context.openNonAlbumModal = (options) => reopened.push(options);
  context.fetch = async (url) => {
    requested.push(new URL(url, 'http://localhost'));
    return { ok: true, status: 200, json: async () => ({
      non_album_tracks: [
        { path: blank, is_problematic: true, problem_reasons: ['Missing album'] },
        { path: flagged, is_problematic: false },
      ],
    }) };
  };

  assert.equal(context.readMissingLooseTrackProblemFlags(context.state.view.non_album_tracks), true);
  await new Promise((resolve) => setImmediate(resolve));
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(requested.length, 1, 'one Loose Tracks read answers every unflagged row');
  assert.equal(requested[0].pathname, '/library/loose-tracks');
  assert.equal(requested[0].searchParams.get('artist'), 'E2E Rarity Artist');
  assert.equal(context.state.view.non_album_tracks[0].is_problematic, true);
  assert.deepEqual(Array.from(context.state.view.non_album_tracks[0].problem_reasons), ['Missing album']);
  assert.equal(reopened.length, 1, 'the open page repaints with its "!"');

  // Every row now holds the server's flag: opening again reads nothing.
  assert.equal(context.readMissingLooseTrackProblemFlags(context.state.view.non_album_tracks), false);
  assert.equal(requested.length, 1);
});

test('opening Loose Tracks reads the flags of rows that never received one, after it renders them', () => {
  const source = fs.readFileSync(path.join(__dirname, '../../../music_app/static/js/runtime/modal-and-overlay-helpers.js'), 'utf8');
  const open = source.slice(source.indexOf('function openNonAlbumModal('));
  assert.match(open.slice(0, open.indexOf(String.fromCharCode(10) + 'function ')), /if \(!hydrationPending\) readMissingLooseTrackProblemFlags\(looseTracks\);/);
});

test('the edited loose rows are read again once the Problematic Files index is idle after the save', async () => {
  const { context } = loadHelper();
  const path = '/music/rarity/queued/02 - Rename Track 2.mp3';
  let indexed = false;
  let reads = 0;
  context.URL = URL;
  context.state.view = { selected_artist: 'E2E Rarity Artist', non_album_tracks: [{ path, title: 'Rename Track 2' }] };
  context.state.ui = { nonAlbumLibraryWide: false };
  context.getNonAlbumModalElements = () => ({ overlay: { hidden: true } });
  context.fetch = async () => {
    reads += 1;
    return { ok: true, status: 200, json: async () => ({ non_album_tracks: [{ path, is_problematic: indexed }] }) };
  };

  await context.refreshLooseTrackProblemFlagsAfterSave([path]);
  assert.equal(Boolean(context.state.view.non_album_tracks[0].is_problematic), false, 'the index pass has not run yet');
  assert.equal(context.refreshLooseTrackProblemFlagsOnIndexIdle({ problematic_index_in_progress: true }), false);
  assert.equal(reads, 1, 'nothing is read while the index pass runs');

  indexed = true;
  assert.equal(context.refreshLooseTrackProblemFlagsOnIndexIdle({ problematic_index_in_progress: false }), true);
  await new Promise((resolve) => setImmediate(resolve));
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(reads, 2);
  assert.equal(context.state.view.non_album_tracks[0].is_problematic, true);
  assert.equal(context.refreshLooseTrackProblemFlagsOnIndexIdle({ problematic_index_in_progress: false }), false, 'read once');
});

test('album cover URLs are versioned by cover_revision, then the published file hash, then the process token', () => {
  // FTC-COVERS-011: an album stored without a cover revision names its cover.jpg by the hash the local cover
  // inventory published for it, as Cover Look Up's card does, instead of a per-process token.
  const readVersion = (url) => new URL(url, 'http://127.0.0.1').searchParams.get('v');
  const album = (fields) => ({
    key: 'mastodon::crack the skye::2009', name: 'Crack The Skye', album_artist: 'Mastodon',
    cover_ref: 'cover-ref-1', ...fields,
  });
  const cases = [
    [{ cover_revision: 'saved-revision', cover_file_sha256: 'file-hash' }, 'saved-revision'],
    [{ cover_file_sha256: 'file-hash' }, 'file-hash'],
    [{}, 'process-process-a'],
  ];
  for (const [fields, expected] of cases) {
    const { context } = loadHelper();
    context.window = context;
    context.__ALBUM_HAVEN_BOOTSTRAP_PAYLOAD__ = { bootstrap: { coverCacheToken: 'process-a' } };
    assert.equal(readVersion(context.buildAlbumDisplayCoverUrl(album(fields))), expected, JSON.stringify(fields));
    assert.equal(readVersion(context.buildAlbumLightboxCoverUrl(album(fields))), expected, JSON.stringify(fields));
  }
});

test('mobile Loose Tracks retires before artist or All Artists tree navigation', () => {
  const { context } = loadHelper();
  const main = new FakeElement('shell-main-surface');
  const overlay = new FakeElement('non-album-modal');
  const listeners = [];
  const leaves = [];
  overlay.hidden = false;
  overlay.classList.toggle = (token, enabled) => {
    if (enabled) overlay.classList.add(token);
    else overlay.classList.remove(token);
  };
  overlay.classList.add('is-mobile-page');
  context.document.body.appendChild(main);
  context.document.body.appendChild(overlay);
  context.document.addEventListener = (name, handler, capture) => {
    if (name === 'click' && capture) listeners.push(handler);
  };
  context.document.removeEventListener = () => {};
  context.document.querySelector = selector => (
    selector === '#non-album-modal:not([hidden])' ? overlay : null
  );
  context.usesMobilePageLayout = () => true;
  context.prepareMobileGalleryNavigation = () => leaves.push('leave');

  context.setNonAlbumPagePresentation(overlay, true);
  assert.equal(listeners.length, 1);
  for (const targetSelector of ['[data-sidebar-artist]', '[data-sidebar-all-artists]', '[data-sidebar-series]']) {
    listeners[0]({
      target: {
        closest: selector => selector.includes(targetSelector) ? {} : null,
      },
    });
  }
  assert.deepEqual(leaves, ['leave', 'leave', 'leave']);
});

test('Loose Tracks remains a non-modal page across mobile and desktop presentation', () => {
  const { context } = loadHelper();
  const main = new FakeElement('shell-main-surface');
  const overlay = new FakeElement('non-album-modal');
  const dialog = new FakeElement('non-album-modal-dialog');
  overlay.hidden = false;
  overlay.classList.toggle = (token, enabled) => {
    if (enabled) overlay.classList.add(token);
    else overlay.classList.remove(token);
  };
  overlay.classList.add('is-mobile-page');
  overlay.querySelector = selector => selector === '.non-album-modal-dialog' ? dialog : null;
  context.document.body.appendChild(main);
  context.document.body.appendChild(overlay);
  context.document.addEventListener = () => {};
  context.document.removeEventListener = () => {};
  context.usesMobilePageLayout = () => true;

  // The phone's page outlet presents it; the desktop page class waits for the desktop layout.
  assert.equal(context.setNonAlbumPagePresentation(overlay, true), false);
  assert.equal(overlay.classList.contains('non-album-modal--page'), false);
  assert.notEqual(dialog.getAttribute('role'), 'dialog', 'a mobile page is never made modal again');

  overlay.classList.remove('is-mobile-page');
  context.usesMobilePageLayout = () => false;
  assert.equal(context.setNonAlbumPagePresentation(overlay, true), true);
  assert.equal(overlay.classList.contains('non-album-modal--page'), true);
  assert.equal(dialog.getAttribute('role'), 'region');
  assert.equal(dialog.getAttribute('aria-modal'), '');
});

test('Loose Tracks indexes problematic paths and snapshots playback once per rendered group', () => {
  const { context } = loadHelper();
  let indexBuilds = 0;
  let playbackSnapshots = 0;
  context.buildProblematicAlbumTrackPathIndex = () => {
    indexBuilds += 1;
    return new Map([['D:/Music/Two.flac', { key: 'problematic' }]]);
  };
  context.getProblematicAlbumForTrackPath = () => {
    throw new Error('Loose Tracks must not scan every problematic album per row');
  };
  context.getPlayerPlaybackSnapshot = () => {
    playbackSnapshots += 1;
    return { paused: true, ended: true };
  };

  const markup = context.buildNonAlbumTrackSectionsMarkup([
    { path: 'D:/Music/One.flac', title: 'One', exception_type: 'Interview' },
    { path: 'D:/Music/Two.flac', title: 'Two', exception_type: 'Interview' },
    { path: 'D:/Music/Three.flac', title: 'Three', exception_type: 'Interview' },
  ]);

  assert.match(markup, /Two/);
  assert.equal(indexBuilds, 1);
  assert.equal(playbackSnapshots, 1);
});

test('library-wide Loose Tracks hydrates when only the selected-artist projection is current', () => {
  const { context } = loadHelper();
  context.URL = URL;
  context.buildApiUrl = view => `/view-data?artist=${encodeURIComponent(view.selected_artist || '')}`;
  context.state.view = {
    selected_artist: 'Neal Morse',
    non_album_tracks: [{ path: '/music/neal/loose.flac' }],
    non_album_tracks_deferred: false,
  };

  assert.equal(context.needsNonAlbumHydration({ libraryWide: true }), true);
  assert.equal(context.needsNonAlbumHydration(), false);
});

test('hydrated library-wide Loose Tracks ignore the deferred artist projection', () => {
  const { context } = loadHelper();
  context.URL = URL;
  context.state.view = {
    non_album_tracks_deferred: true,
    library_non_album_tracks: [{ path: '/music/library/loose.flac' }],
  };
  context.state.view.library_non_album_tracks_hydrated_scope = context.getLibraryNonAlbumScopeKey();

  assert.equal(context.needsNonAlbumHydration({ libraryWide: true }), false);
  assert.equal(context.needsNonAlbumHydration(), true);
});

test('stale non-album hydration cannot reclaim a newer collection modal request', () => {
  const { context } = loadHelper();
  context.state.ui.nonAlbumLibraryWide = true;
  context.state.ui.nonAlbumCollectionName = 'Road';

  assert.equal(context.isCurrentNonAlbumModalRequest({ libraryWide: true, collectionName: 'Night' }), false);
  assert.equal(context.isCurrentNonAlbumModalRequest({ libraryWide: true, collectionName: 'Road' }), true);
});

test('artist loose-track availability retries a deferred snapshot and follows inventory revision', async () => {
  const { context } = loadHelper();
  const requested = [];
  const responses = [
    { non_album_track_count: 0, non_album_tracks_deferred: true },
    { non_album_track_count: 2 },
  ];
  context.URL = URL;
  context.updateGalleryMainControls = () => {};
  context.state.status = { inventory_mutation_revision: 7 };
  context.state.view = {
    selected_artist: 'Agalloch',
    visible_library_categories: ['main_library'],
    non_album_tracks: [],
    non_album_tracks_deferred: true,
  };
  context.fetch = async (url) => {
    requested.push(String(url));
    return { ok: true, status: 200, json: async () => responses.shift() };
  };

  assert.equal(await context.hydrateArtistNonAlbumAvailability(), 0);
  assert.equal(context.hasHydratedArtistNonAlbumAvailability(), false);
  assert.equal(await context.hydrateArtistNonAlbumAvailability(), 2);

  const url = new URL(requested[0], 'http://localhost');
  assert.equal(url.pathname, '/library/loose-tracks');
  assert.equal(url.searchParams.get('artist'), 'Agalloch');
  assert.equal(url.searchParams.get('availability'), '1');
  assert.equal(url.searchParams.get('inventory_revision'), '7');
  assert.equal(context.state.view.non_album_tracks_deferred, true);
  assert.equal(context.hasHydratedArtistNonAlbumAvailability(), true);
  context.state.status.inventory_mutation_revision = 8;
  assert.equal(context.hasHydratedArtistNonAlbumAvailability(), false);
});

test('non-album Edit Tags supports narrow private web and rejects denied mutation', () => {
  const { context } = loadHelper();
  context.state.view = { non_album_tracks: [{ path: '/fixture/song.flac' }] };
  context.isMobileClient = () => true;
  context.closeNonAlbumModal = () => {};
  context.showRepairAlert = () => {};
  const edited = [];
  context.openTagEditor = album => edited.push(album);
  context.window.AlbumHavenCapabilities = {
    clientSurface: 'private_web',
    allows: action => action === 'library.files.edit_tags',
  };

  context.openNonAlbumTagEditor();
  assert.equal(edited.length, 1);

  context.window.AlbumHavenCapabilities.allows = () => false;
  context.openNonAlbumTagEditor();
  assert.equal(edited.length, 1);
});

test('library-wide Loose Tracks list nothing when a search found no loose tracks (owner 2026-11-21)', async () => {
  const { context } = loadHelper();
  const requested = [];
  context.updateGalleryMainControls = () => {};
  context.URL = URL;
  context.buildApiUrl = (view) => `/view-data?q=${encodeURIComponent(view.query || '')}&artist=${encodeURIComponent(view.selected_artist || '')}`;
  context.fetch = async (url) => {
    requested.push(String(url));
    const query = new URL(url, 'http://localhost').searchParams.get('q');
    return { ok: true, status: 200, json: async () => ({
      library_non_album_tracks: query ? [] : [{ path: 'C:/Music/Начало Века/loose.mp3', title: 'Тебя ждала' }],
    }) };
  };
  context.state.view = { query: 'lost', selected_artist: 'Art Zoyd' };
  // The search indicator only probes the query-scoped request.
  await context.hydrateDeferredNonAlbumTracks({ libraryWide: true });
  await context.hydrateDeferredNonAlbumTracks({ libraryWide: true });
  assert.equal(requested.length, 1);
  assert.equal(context.hasHydratedLibraryNonAlbumTracks(), false);
  // Opening Loose Tracks during that search lists nothing, as the tree's 0 says; it never asks for the whole library.
  await context.hydrateDeferredNonAlbumTracks({ libraryWide: true, resolveLibrary: true });
  // The query-scoped request never depends on the auto-selected artist.
  assert.deepEqual(requested.map((url) => new URL(url, 'http://localhost').searchParams.get('artist')), [null]);
  assert.deepEqual(requested.map((url) => new URL(url, 'http://localhost').searchParams.get('q')), ['lost']);
  assert.deepEqual(Array.from(context.getVisibleNonAlbumTracks({ libraryWide: true })), []);
  assert.equal(context.hasNonAlbumSearchMatches({ libraryWide: true }), false);
});

test('library-wide collections survive an artist view replacement without another request', async () => {
  const { context } = loadHelper();
  context.URL = URL;
  context.updateGalleryMainControls = () => {};
  let requests = 0;
  context.fetch = async () => {
    requests += 1;
    return { ok: true, status: 200, json: async () => ({
      library_non_album_tracks: [{
        path: 'C:/Music/night.mp3',
        exception_type: 'Custom Collection',
        custom_collection_name: 'Night',
      }],
    }) };
  };

  await context.hydrateDeferredNonAlbumTracks({ libraryWide: true, resolveLibrary: true });
  const hydratedScope = context.state.view.library_non_album_tracks_hydrated_scope;
  context.state.view = {
    selected_artist: 'An Artist',
    visible_library_categories: [],
    library_non_album_tracks: [],
    library_non_album_tracks_hydrated_scope: hydratedScope,
  };

  const tracks = await context.hydrateDeferredNonAlbumTracks({ libraryWide: true, resolveLibrary: true });

  assert.equal(requests, 1);
  assert.deepEqual(Array.from(tracks, track => track.custom_collection_name), ['Night']);
  assert.equal(context.state.view.library_non_album_tracks, tracks);
});

test('Loose Tracks opened after an artist page shows the library tracks, not an empty list', async () => {
  // Owner 2026-11-16: "opened loose tracks once. Went to artist tree opened ... specific artists, returned to
  // loose tracks - none of the items shows any tracks in it when opened. Page loads empty". Browser repro:
  // after an artist page the view held library_non_album_tracks [] with the library scope still marked hydrated.
  const { context } = loadHelper();
  context.URL = URL;
  context.updateGalleryMainControls = () => {};
  context.fetch = async () => ({ ok: true, status: 200, json: async () => ({
    library_non_album_tracks: [
      { path: 'C:/Music/night.mp3', exception_type: 'Custom Collection', custom_collection_name: 'Night' },
      { path: 'C:/Music/loose.mp3', title: 'Loose' },
    ],
  }) });
  await context.hydrateDeferredNonAlbumTracks({ libraryWide: true, resolveLibrary: true });
  const hydratedScope = context.state.view.library_non_album_tracks_hydrated_scope;
  context.state.view = {
    selected_artist: 'Sample Artist',
    visible_library_categories: [],
    library_non_album_tracks: [],
    library_non_album_tracks_hydrated_scope: hydratedScope,
  };

  assert.equal(context.needsNonAlbumHydration({ libraryWide: true }), false);
  assert.equal(context.getVisibleNonAlbumTracks({ libraryWide: true }).length, 2);
  assert.deepEqual(Array.from(context.getVisibleNonAlbumTracks({ libraryWide: true, collectionName: 'Night' }),
    track => track.path), ['C:/Music/night.mp3']);
});

test('side-panel Loose Tracks ignore the selected artist page and its source scope', async () => {
  // Owner 2026-11-16: open a band, then Loose Tracks, then a collection: "no tracks". "When I go to the side
  // bar and click Loose Tracks it should not read or react to anything that is selected on Artist tree or
  // gallery. It should react to the search".
  const { context } = loadHelper();
  context.URL = URL;
  context.updateGalleryMainControls = () => {};
  context.fetch = async () => ({ ok: true, status: 200, json: async () => ({
    library_non_album_tracks: [
      { path: 'C:/Music/night.mp3', exception_type: 'Custom Collection', custom_collection_name: 'Night' },
      { path: 'C:/Music/loose.mp3', title: 'Loose' },
    ],
  }) });
  context.state.view = {
    selected_artist: 'Sample Artist',
    visible_library_categories: ['main_library', 'new_arrivals', 'hoard'],
    non_album_library_categories: ['main_library'],
    non_album_tracks: [],
  };
  context.state.gallery = { mainState: {} };
  context.activeGallerySourceCategories = () => ['main_library', 'new_arrivals', 'hoard'];
  context.gallerySourceScopesEqual = (left, right) => left.length === right.length;

  await context.hydrateDeferredNonAlbumTracks({ libraryWide: true, resolveLibrary: true });

  assert.equal(context.getVisibleNonAlbumTracks({ libraryWide: true }).length, 2);
  assert.deepEqual(Array.from(context.getVisibleNonAlbumTracks({ libraryWide: true, collectionName: 'Night' }),
    track => track.path), ['C:/Music/night.mp3']);
  assert.equal(context.getVisibleNonAlbumTracks().length, 0, "the artist's own Non-album tracks keep their scope check");
});

test('opening library-wide Loose Tracks resolves beyond a completed search probe', () => {
  const start = helperSource.indexOf('function openNonAlbumModal(options = {})');
  const end = helperSource.indexOf('function openNonAlbumTagEditor()', start);
  assert.ok(start >= 0 && end > start);
  assert.match(
    helperSource.slice(start, end),
    /hydrateDeferredNonAlbumTracks\(\{\s*libraryWide,\s*resolveLibrary:\s*true,\s*collectionName\s*\}\)/,
  );
});

test('Loose Tracks tree entry retains library navigation as its mobile parent', () => {
  const start = helperSource.indexOf('function openLooseTracksPage(options = {})');
  const end = helperSource.indexOf('function openNonAlbumModal(options = {})', start);
  assert.ok(start >= 0 && end > start);
  assert.match(
    helperSource.slice(start, end),
    /openNonAlbumModal\(\{[^}]*navigationSource:\s*'library-tree'/s,
  );
});

test('collection detail filters exact assignments and shows paths only when the server sent them', () => {
  const { context } = loadHelper();
  const items = [
    { path: 'C:/Music/Night/a.flac', display_path: 'Night/a.flac', title: 'A', exception_type: 'Custom Collection', custom_collection_name: 'Night' },
    { path: 'C:/Music/Road/b.flac', display_path: 'Road/b.flac', title: 'B', exception_type: 'Custom Collection', custom_collection_name: 'Road' },
  ];
  // The server sends display paths only to viewers allowed to read library paths.
  const withoutPaths = items.map(({ display_path: _path, ...item }) => item);
  const member = context.buildNonAlbumTrackSectionsMarkup(withoutPaths, { collectionName: 'Night' });
  assert.match(member, />A</);
  assert.doesNotMatch(member, />B</);
  assert.doesNotMatch(member, /data-cdt-column="path"|class="album-track-table__path"|title="Night\/a\.flac"/);
  assert.doesNotMatch(member, />Custom Collection/);

  const owner = context.buildNonAlbumTrackSectionsMarkup(items, { collectionName: 'Night' });
  assert.match(owner, /data-cdt-column="path"/);
  assert.match(owner, /Night\/a\.flac/);
  const detail = context.buildCustomCollectionDetailMarkup(items, 'Night');
  assert.match(detail, /custom-collection-detail__art/);
  assert.match(detail, /class="custom-collection-detail track-modal-body"/);
  assert.match(detail, /class="custom-collection-detail__art track-modal-cover" hidden/);
  assert.match(detail, /class="custom-collection-detail__tracks track-modal-main"/);
  assert.doesNotMatch(detail, /data-choose-custom-collection-artwork="Night"|class="album-artbox__add"/);
  assert.doesNotMatch(detail, /custom-collection-detail__plus/);
  const emptyArtwork = context.buildCustomCollectionArtworkMarkup('Night');
  assert.match(
    emptyArtwork,
    /data-custom-collection-artwork-input="Night"><\/span><\/span>$/,
    'the shared artbox must own the file input its add action opens',
  );
  assert.doesNotMatch(detail, /album-artbox__missing-disc|album-artbox__missing-slash/);
  const readyDetail = context.buildCustomCollectionDetailMarkup(items, 'Night', {
    image_url: '/api/custom-collections/artwork/image?collection_name=Night&revision=2',
    revision: 2,
  });
  assert.match(readyDetail, /album-artbox album-artbox--ready/);
  assert.match(readyDetail, /src="\/api\/custom-collections\/artwork\/image\?collection_name=Night(?:&|&amp;)revision=2"/);
  assert.match(readyDetail, /data-edit-custom-collection-artwork="Night"/);
  const emptyDetail = context.buildCustomCollectionDetailMarkup([], 'Night');
  assert.match(emptyDetail, /custom-collection-detail__art track-modal-cover" hidden><\/div>/);
  assert.doesNotMatch(emptyDetail, /album-artbox album-artbox--add/);
  assert.match(emptyDetail, /No tracks are assigned to this collection\./);
  const emptyHeaderArt = context.buildCustomCollectionHeaderArtworkMarkup('Night');
  assert.match(emptyHeaderArt, /custom-collection-header-art/);
  assert.match(emptyHeaderArt, /album-artbox album-artbox--add/);
  const readyHeaderArt = context.buildCustomCollectionHeaderArtworkMarkup('Night', {
    image_url: '/collection-night.jpg',
  });
  assert.match(readyHeaderArt, /custom-collection-header-art[^>]*hidden/);
  assert.doesNotMatch(readyHeaderArt, /album-artbox/);
});

test('collection artwork uses one metadata read and one explicit file save without rebuilding tracks', async () => {
  const { context } = loadHelper();
  const requests = [];
  context.fetch = async (url, options = {}) => {
    requests.push({ url, options });
    return {
      ok: true,
      json: async () => ({
        ok: true,
        artwork: {
          collection_name: 'Night',
          revision: requests.length,
          image_url: `/collection-night-${requests.length}.jpg`,
        },
      }),
    };
  };
  context.fileToDataUrl = async () => 'data:image/png;base64,AAAA';

  await context.loadCustomCollectionArtwork('Night');
  await context.saveCustomCollectionArtworkFile('Night', { name: 'night.png' });

  assert.equal(requests.length, 2);
  assert.match(requests[0].url, /^\/api\/custom-collections\/artwork\?collection_name=Night$/);
  assert.equal(requests[1].url, '/api/custom-collections/artwork');
  assert.equal(requests[1].options.method, 'POST');
  assert.deepEqual(JSON.parse(requests[1].options.body), {
    collection_name: 'Night',
    data_url: 'data:image/png;base64,AAAA',
    filename: 'night.png',
  });
  assert.equal(
    vm.runInContext("state.ui.customCollectionArtworkByName.Night.image_url", context),
    '/collection-night-2.jpg',
  );
});

test('collection artwork swaps between the compact header add control and body artbox', () => {
  const { context } = loadHelper();
  const body = { hidden: false, innerHTML: '' };
  const header = { hidden: true, innerHTML: '' };
  context.document.querySelector = selector => (
    selector === '.custom-collection-detail__art' ? body
      : selector === '.non-album-modal-header .custom-collection-header-art' ? header
        : null
  );
  context.state.ui.nonAlbumCollectionName = 'Night';
  context.state.ui.customCollectionArtworkByName = { Night: null };

  context.renderCurrentCustomCollectionArtwork('Night');
  assert.equal(body.hidden, true);
  assert.equal(body.innerHTML, '');
  assert.equal(header.hidden, false);
  assert.match(header.innerHTML, /album-artbox--add/);

  context.state.ui.customCollectionArtworkByName.Night = { image_url: '/night.jpg' };
  context.renderCurrentCustomCollectionArtwork('Night');
  assert.equal(body.hidden, false);
  assert.match(body.innerHTML, /album-artbox--ready/);
  assert.equal(header.hidden, true);
  assert.equal(header.innerHTML, '');
});

test('library-wide Loose Tracks shows stars, Love and your plays, and no popularity', () => {
  const { context } = loadHelper();
  loadLooseTracksHeaderOwners(context);
  context.window.AlbumHavenCapabilities = { isCurrentLibraryOwner: () => true, allows: () => true };
  const markup = context.buildNonAlbumTrackSectionsMarkup([{
    path: 'C:/Music/Loose.flac',
    title: 'Loose',
    exception_type: '',
    track_preference: { rating: 4, love_tier: 'loved' },
  }]);

  assert.match(markup, />Track</);
  assert.match(markup, />Rating</);
  assert.match(markup, /aria-valuenow="4"/);
  assert.match(markup, /data-love-tier="loved"/);
  assert.match(markup, />Plays</);
  assert.doesNotMatch(markup, />Popularity</);
});

test('collection detail and All Loose Tracks use the identical supported table columns', () => {
  const { context } = loadHelper();
  loadLooseTracksHeaderOwners(context);
  context.window.AlbumHavenCapabilities = { isCurrentLibraryOwner: () => true, allows: () => true };
  const track = {
    path: 'C:/Music/Night/a.flac',
    display_path: 'Night/a.flac',
    title: 'A',
    artist: 'Artist',
    year: 2001,
    duration_seconds: 125,
    exception_type: 'Custom Collection',
    custom_collection_name: 'Night',
    track_preference: { rating: 4, love_tier: 'loved' },
    track_stats: { scrobble_count: 23 },
    track_popularity: { is_visible: true, scrobble_count: 4200 },
  };
  const collection = context.buildNonAlbumTrackSectionsMarkup([track], { collectionName: 'Night' });
  const looseTracks = context.buildNonAlbumTrackSectionsMarkup([{ ...track, exception_type: '' }]);
  for (const markup of [collection, looseTracks]) {
    for (const label of ['Track', 'File path', 'Rating', 'Length']) assert.match(markup, new RegExp(`>${label}<`));
    assert.match(markup, />Plays</);
  assert.doesNotMatch(markup, />Popularity</);
    assert.match(markup, /--cdt-mobile-columns: var\(--album-track-preference-columns\)/);
  }
  const columns = markup => [...markup.matchAll(/data-cdt-column="([^"]+)"/g)].map(match => match[1]);
  assert.deepEqual(columns(collection), columns(looseTracks));
});

test('non-album row adapter preserves opaque member playback references', () => {
  const { context } = loadHelper();
  context.window.AlbumHavenCapabilities = {
    isCurrentLibraryOwner: () => false,
    allows: () => true,
  };

  const markup = context.buildNonAlbumTrackSectionsMarkup([{
    title: 'Path-free song',
    artist: 'Member Artist',
    exception_type: 'Custom Collection',
    custom_collection_name: 'Night',
    media_ref: 'opaque-resume-token',
    playback_ref: 'opaque-playback-ref',
    playback_ref_expires_at: '2099-01-01T00:00:00Z',
  }], { collectionName: 'Night' });

  assert.match(markup, /data-track-row-path="opaque-resume-token"/);
  assert.match(markup, /data-media-ref="opaque-resume-token"/);
  assert.match(markup, /data-playback-ref="opaque-playback-ref"/);
  assert.match(markup, /data-playback-ref-expires-at="2099-01-01T00:00:00Z"/);
  assert.doesNotMatch(markup, /data-cdt-column="path"/);
});

test('closing Loose Tracks clears its Custom Collections selection', () => {
  // Owner 2026-11-15: after the logo closed a collection, the tree still showed it selected.
  const { context } = loadHelper();
  const overlay = new FakeElement('non-album-modal');
  overlay.hidden = false;
  overlay.querySelector = () => null;
  context.document.body.appendChild(overlay);
  context.document.removeEventListener = () => {};
  context.dismissMobilePage = () => false;
  let overlayHiddenWhenSynced = null;
  context.syncLibraryNavigationAfterPageChange = () => { overlayHiddenWhenSynced = overlay.hidden; };

  context.closeNonAlbumModal();

  assert.equal(overlayHiddenWhenSynced, true);
});

test('opening Loose Tracks by any route selects its Custom Collections row', () => {
  // Owner 2026-11-16: after Back then Forward the collection page was open with nothing selected.
  const { context } = loadHelper();
  const overlay = new FakeElement('non-album-modal');
  overlay.hidden = true;
  overlay.addEventListener = () => {};
  for (const element of [new FakeElement('shell-main-surface'), overlay,
    new FakeElement('non-album-modal-header'), new FakeElement('non-album-modal-table')]) {
    context.document.body.appendChild(element);
  }
  context.document.querySelectorAll = () => [];
  context.document.addEventListener = () => {};
  context.document.removeEventListener = () => {};
  context.buildLooseTracksPageHeaderHtml = () => '';
  context.buildLooseTracksHeaderActionsHtml = () => '';
  context.URL = URL;
  let visibleWhenSynced = null;
  context.syncLibraryNavigationAfterPageChange = () => {
    visibleWhenSynced = !overlay.hidden && context.state.ui.nonAlbumCollectionName;
  };

  context.openNonAlbumModal({ libraryWide: true, collectionName: 'Night' });

  assert.equal(visibleWhenSynced, 'Night');
});

test('a loading collection page shows its tree count, and All Loose Tracks only its own search total', () => {
  // Audit 2026-11-18 #5/#7: a collection said "0 tracks" while its rows loaded, next to a tree row saying 85.
  const { context } = loadHelper();
  const overlay = new FakeElement('non-album-modal');
  overlay.hidden = true;
  overlay.addEventListener = () => {};
  for (const element of [new FakeElement('shell-main-surface'), overlay,
    new FakeElement('non-album-modal-header'), new FakeElement('non-album-modal-table')]) {
    context.document.body.appendChild(element);
  }
  context.document.querySelectorAll = () => [];
  context.document.addEventListener = () => {};
  context.document.removeEventListener = () => {};
  const subtitles = [];
  context.buildLooseTracksPageHeaderHtml = ({ subtitle }) => { subtitles.push(subtitle); return ''; };
  context.buildLooseTracksHeaderActionsHtml = () => '';
  context.URL = URL;
  context.syncLibraryNavigationAfterPageChange = () => {};
  context.hydrateDeferredNonAlbumTracks = () => new Promise(() => {});
  const catalogCounts = { Night: 85 };
  context.customCollectionCatalogTrackCount = (name = '') => catalogCounts[name];

  context.openNonAlbumModal({ libraryWide: true, collectionName: 'Night' });
  context.openNonAlbumModal({ libraryWide: true, collectionName: 'Unknown' });
  context.openNonAlbumModal({ libraryWide: true, collectionName: '' });
  catalogCounts[''] = 814;
  context.openNonAlbumModal({ libraryWide: true, collectionName: '' });

  // Without a known total, the page says it is loading instead of a number.
  const loading = 'Loading loose tracks across the library…';
  assert.deepEqual(subtitles, ['85 tracks', loading, loading, '814 tracks']);
});

test('collections with artwork open in their final layout: artwork is known before they open', async () => {
  // Owner 2026-11-16: "table left aligned, artbox in the header, then it blinks removes artbox, table shifts to
  // the right to have a big artbox before it ... Would be great if such a collection just loads with big artbox
  // in place, header in place, and table that just loads internal data".
  const { context } = loadHelper();
  const requested = [];
  context.fetch = async (url) => {
    requested.push(String(url));
    const name = new URL(String(url), 'http://localhost').searchParams.get('collection_name');
    return { ok: true, status: 200, json: async () => ({ ok: true, artwork: name === 'Night'
      ? { image_url: '/api/custom-collections/artwork/image?collection_name=Night&revision=1' } : null }) };
  };
  const images = [];
  context.Image = class { set src(value) { images.push(value); } };
  context.state.ui.customCollectionArtworkByName = { Known: null };

  await context.prefetchCustomCollectionArtwork(['Night', 'Plain', 'Known']);

  assert.equal(requested.length, 2, 'already known collections are not asked again');
  assert.equal(context.state.ui.customCollectionArtworkByName.Night.image_url.includes('Night'), true);
  assert.equal(context.state.ui.customCollectionArtworkByName.Plain, null);
  assert.deepEqual(images, ['/api/custom-collections/artwork/image?collection_name=Night&revision=1']);
  const loading = context.buildCustomCollectionDetailMarkup([], 'Night', context.state.ui.customCollectionArtworkByName.Night,
    { tracksHtml: '<div class="loading-table"></div>' });
  assert.match(loading, /custom-collection-detail__art track-modal-cover">[^]*<img/);
  // Owner 2026-11-17: the collection cover opens full size in the album-cover lightbox; Edit stays separate.
  assert.match(loading, /<button class="track-modal-cover-button" type="button" data-open-lightbox="1" data-cover-src="\/api\/custom-collections\/artwork\/image\?collection_name=Night&(amp;)?revision=1"[^>]*><img [^>]*><\/button><span class="album-artbox__overlay">/);
  assert.match(loading, /custom-collection-detail__tracks track-modal-main"><div class="loading-table"><\/div>/);
  assert.match(context.buildCustomCollectionHeaderArtworkMarkup('Night', context.state.ui.customCollectionArtworkByName.Night), /hidden/);
});

test('right-clicking Loose Tracks rows offers Edit Tags for the selection, only to editors on desktop', () => {
  // Owner 2026-11-16: a right-click menu on selected tracks with Edit Tags, like the album-card menu.
  const { context } = loadHelper();
  context.isMobileClient = () => false;
  context.usesMobilePageLayout = () => false;
  let canEdit = true;
  context.document.querySelector = (selector) => (
    selector === '#non-album-modal [data-open-non-album-tag-editor="1"]' && canEdit ? {} : null
  );
  let selected = ['a', 'b'];
  vm.runInContext('nonAlbumTrackSelectionController = globalThis.__controller;', Object.assign(context, {
    __controller: {
      rowFromEvent: (event) => event.row,
      pathForRow: (row) => row?.path || '',
      getSelectedPaths: () => [...selected],
      sync: (paths) => { selected = [...paths]; },
    },
  }));
  const rightClick = (path) => ({ row: { path }, clientX: 40, clientY: 50 });

  assert.equal(context.showLooseTracksContextMenu(rightClick('b')), true);
  const menu = context.document.getElementById('loose-tracks-context-menu');
  assert.equal(menu.hidden, false);
  assert.deepEqual(selected, ['a', 'b'], 'a right-click on a selected track keeps the multi-selection');
  assert.match(menu.innerHTML, /data-open-non-album-tag-editor="1"[^>]*>Edit Tags</);

  context.hideLooseTracksContextMenu();
  assert.equal(context.showLooseTracksContextMenu(rightClick('c')), true);
  assert.deepEqual(selected, ['c'], 'a right-click on an unselected track selects just that track');

  canEdit = false;
  context.hideLooseTracksContextMenu();
  assert.equal(context.showLooseTracksContextMenu(rightClick('a')), false);
  assert.equal(menu.hidden, true);
});

test('non-album artist folder match is literal and never drops a plural s', () => {
  // Owner 2026-11-18: search is literal; "Beatle" is not the folder "Beatles".
  const { context } = loadHelper();
  const tracks = [
    { artist: 'Unknown', display_path: 'Rock/Beatles/song.mp3' },
    { artist: 'Unknown', display_path: 'Rock/Beatle/song.mp3' },
  ];
  context.state.view = { selected_artist: 'Beatle', non_album_tracks: tracks };
  assert.deepEqual(Array.from(context.getVisibleNonAlbumTracks()), [tracks[1]]);
});

test('the Interviews page lists only Interview loose tracks under the title Interviews (owner 2026-11-21)', () => {
  const { context } = loadHelper();
  const tracks = [
    { path: 'a.mp3', title: 'Talk', exception_type: 'Interview' },
    { path: 'b.mp3', title: 'Rare', exception_type: 'Non-album rarity' },
    { path: 'c.mp3', title: 'Car song', exception_type: 'Custom Collection', custom_collection_name: '@interviews' },
  ];
  context.URL = URL;
  context.state.view = { library_non_album_tracks: tracks };
  context.state.view.library_non_album_tracks_hydrated_scope = context.getLibraryNonAlbumScopeKey();
  const key = context.LOOSE_TRACKS_INTERVIEWS_KEY ?? '@interviews';
  assert.deepEqual(Array.from(context.getVisibleNonAlbumTracks({ libraryWide: true, collectionName: key }), (track) => track.title), ['Talk']);
  assert.equal(context.looseTracksPageTitle(key), 'Interviews');
  // Owner 2026-11-22: "Interviews table is empty": the table filtered the page's tracks again, as a collection.
  const table = context.planNonAlbumTrackSections(tracks, { collectionName: key }).config;
  assert.deepEqual(Array.from(table.groups[0].tracks, (track) => track.path || track.trackPath), ['a.mp3']);
  assert.equal(context.looseTracksPageTitle('Night'), 'Night');
});

// COLL-SEARCH-CLEAR-01 harness: the real page render and TrackSelectionController over a table whose rows are read
// from its markup; a full repaint makes new row objects, an appended chunk keeps the rows already drawn.
function searchClearPage() {
  const fixture = openLooseTracksFixture();
  const { context, table } = fixture;
  context.updateGalleryMainControls = () => {};
  context.readMissingLooseTrackProblemFlags = () => false;
  context.attachSharedPlayer = () => {};
  context.syncAlbumTrackTableSections = () => {};
  let drawnHtml = '';
  let rows = new Map();
  const rowFor = (path) => {
    if (!rows.has(path)) {
      const style = new Map();
      rows.set(path, { dataset: { trackRowPath: path }, isConnected: true, classList: new FakeClassList(),
        style: { setProperty: (name, value) => style.set(name, value), removeProperty: (name) => style.delete(name),
          getPropertyValue: (name) => style.get(name) ?? '' },
        setAttribute() {}, removeAttribute() {} });
    }
    return rows.get(path);
  };
  table.querySelectorAll = (selector) => {
    if (selector !== '[data-track-row-path]') return [];
    if (!table.innerHTML.startsWith(drawnHtml)) rows = new Map();
    drawnHtml = table.innerHTML;
    return [...table.innerHTML.matchAll(/data-track-row-path="([^"]+)"/gu)].map(([, path]) => rowFor(path));
  };
  table.querySelector = (selector) => (/^\[id="loose-track-table-tracks-\d+"\]$/u.test(selector) ? {
    querySelector: (inner) => (inner === '.compact-data-table-body'
      ? { insertAdjacentHTML: (_where, html) => { table.innerHTML += html; } } : null),
  } : null);
  const revealed = [];
  context.revealAlbumTrackTableRow = (row) => revealed.push(row);
  const held = [];
  context.keepAlbumTrackTableRowRevealed = (row, duration) => held.push({ path: row.dataset.trackRowPath, duration });
  const timers = [];
  context.scheduleBrowserTimeout = (callback, delay) => { timers.push({ callback, delay }); return timers.length; };
  const show = (query, tracks) => {
    context.state.view = { query, library_non_album_tracks: tracks };
    context.state.view.library_non_album_tracks_hydrated_scope = context.getLibraryNonAlbumScopeKey();
  };
  const settleFrames = () => { for (let frame = 0; frame < 20; frame += 1) fixture.flushAnimationFrame(); };
  const row = (path) => table.querySelectorAll('[data-track-row-path]').find(item => item.dataset.trackRowPath === path);
  return { ...fixture, show, settleFrames, row, revealed, held, timers };
}

const looseTrack = (index) => ({ path: `D:/Loose/${index}.mp3`, title: `Track ${index}`, duration_seconds: 60 });

test('COLL-SEARCH-CLEAR-01: a cleared search keeps its selection and reveals and flashes its first found track, also in a later batch', () => {
  const page = searchClearPage();
  const { context } = page;
  const full = Array.from({ length: 250 }, (_unused, index) => looseTrack(index));
  const found = full[230].path;
  const selected = full[240].path;
  page.show('night', [full[230], full[240]]);
  context.openNonAlbumModal({ libraryWide: true });
  page.settleFrames();
  context.nonAlbumTrackSelectionController.sync([selected]);

  page.show('', full);
  context.refreshOpenLooseTracksPage();
  page.settleFrames();

  assert.ok(page.row(full[249].path), 'every batch of the full list is drawn');
  assert.deepEqual(page.revealed.map(item => item.dataset.trackRowPath), [found], 'the first found track is revealed');
  assert.deepEqual(page.held, [{ path: found, duration: 2400 + 250 }], 'and held in view while it flashes');
  assert.equal(page.row(found).classList.contains('album-track-table__row--found'), true, 'and flashes');
  assert.equal(page.row(selected).classList.contains('album-track-table__row--selected'), true, 'the selection is kept');
  assert.deepEqual(Array.from(context.nonAlbumTrackSelectionController.getSelectedPaths()), [selected]);
  // LOOSE-SEARCH-CLEAR-01 (owner): exactly two slow blinks, 1.2 s each, then the highlight goes.
  assert.equal(page.timers.at(-1).delay, 2400 + 250, 'the class goes just after the second blink ends');
  assert.equal(page.row(found).style.getPropertyValue('animation-delay'), '', 'the first draw blinks from the start');

  // A redraw while it flashes (a late answer) keeps it in view and flashing for the time left, continuing the same
  // two blinks rather than starting them again on the new row.
  context.__now += 1000;
  context.repaintNonAlbumPage(true);
  page.settleFrames();
  assert.deepEqual(page.revealed.map(item => item.dataset.trackRowPath), [found, found]);
  assert.deepEqual(page.held.at(-1), { path: found, duration: 1400 + 250 }, 'the redrawn row is held for the time left');
  assert.equal(page.row(found).classList.contains('album-track-table__row--found'), true);
  assert.equal(page.row(found).style.getPropertyValue('animation-delay'), '-1000ms');
  assert.equal(page.timers.at(-1).delay, 1400 + 250);
  page.timers.at(-1).callback();
  assert.equal(page.row(found).classList.contains('album-track-table__row--found'), false, 'the flash fades away');
  assert.equal(page.row(found).style.getPropertyValue('animation-delay'), '');
  assert.equal(context.state.ui.looseTracksFoundRow, null);

  // Afterwards a redraw for the same search reveals and flashes nothing.
  context.repaintNonAlbumPage(true);
  page.settleFrames();
  assert.equal(page.revealed.length, 2);
  assert.equal(page.row(found).classList.contains('album-track-table__row--found'), false);
});

// LOOSE-SEARCH-CLEAR-01 (owner: "it stays somewhere, but not at that find"): the paged list (0361) holds only its
// first page when a search is cleared, so a found track further down was never drawn, revealed or flashed. One read
// reaches through it from where the held rows end, and its row is revealed and blinks when it arrives.
test('LOOSE-SEARCH-CLEAR-01: a cleared search reads through a found track on a later page, then reveals and flashes it', async () => {
  const page = searchClearPage();
  const { context } = page;
  const total = 10, pageRows = 3;
  const full = Array.from({ length: total }, (_unused, index) => looseTrack(index));
  const requested = [];
  context.fetch = async (input) => {
    const url = new URL(String(input), 'http://localhost');
    requested.push(url);
    const start = Number(url.searchParams.get('after') || 0);
    const through = full.findIndex(track => track.path === url.searchParams.get('through'));
    const rows = through >= start ? Math.ceil((through - start + 1) / pageRows) * pageRows : pageRows;
    const end = Math.min(total, start + rows);
    return { ok: true, status: 200, json: async () => ({
      library_non_album_tracks: full.slice(start, end),
      loose_tracks_page: { after: end < total ? String(end) : null },
      loose_tracks_totals: { track_count: total, duration_seconds: total * 60,
        sections: [{ exception_type: '', custom_collection_name: '', track_count: total, duration_seconds: total * 60 }] },
    }) };
  };
  const settle = async () => {
    for (let turn = 0; turn < 6; turn += 1) {
      for (let tick = 0; tick < 20; tick += 1) await Promise.resolve();
      page.settleFrames();
    }
  };
  context.state.view = { query: '' };
  await context.hydrateLibraryNonAlbumTracks({ resolveLibrary: true });
  const unsearched = context.state.view;
  context.openNonAlbumModal({ libraryWide: true });
  await settle();
  assert.deepEqual(requested.map(url => url.searchParams.get('after')), [null]);
  assert.equal(page.row(full[7].path), undefined, 'the found track is not on the first page');

  page.show('night', [full[7]]);
  context.refreshOpenLooseTracksPage();
  await settle();
  context.state.view = unsearched;
  context.refreshOpenLooseTracksPage();
  await settle();

  assert.deepEqual(requested.slice(1).map(url => [url.searchParams.get('after'), url.searchParams.get('through')]),
    [['3', full[7].path]], 'one read, from where the held rows end, through the found track');
  assert.ok(page.row(full[7].path), 'the found track is drawn');
  assert.deepEqual(page.revealed.map(item => item.dataset.trackRowPath), [full[7].path], 'and revealed');
  assert.equal(page.row(full[7].path).classList.contains('album-track-table__row--found'), true, 'and flashes');
  assert.equal(page.timers.at(-1).delay, 2400 + 250, 'for the whole two blinks');
  assert.equal(context.state.ui.looseTracksPendingFound, null);

  // A found track the list no longer lists ends after that one read: nothing waits for it.
  context.__now += 4000;
  page.show('night', [{ ...looseTrack(99) }]);
  context.refreshOpenLooseTracksPage();
  await settle();
  context.state.view = unsearched;
  context.refreshOpenLooseTracksPage();
  await settle();
  assert.equal(requested.length, 3, 'one more read');
  assert.equal(context.state.ui.looseTracksPendingFound, null);
  assert.equal(page.revealed.length, 1);
});

test('COLL-SEARCH-CLEAR-01: a cleared search on a collection page reveals the found track in that collection', () => {
  const page = searchClearPage();
  const { context } = page;
  const full = Array.from({ length: 6 }, (_unused, index) => ({ ...looseTrack(index),
    exception_type: 'Custom Collection', custom_collection_name: 'Night' }));
  context.buildCustomCollectionDetailMarkup = (_tracks, _name, _artwork, { tracksHtml }) => tracksHtml;
  context.loadCustomCollectionArtwork = async () => null;
  page.show('night', [full[4]]);
  context.openNonAlbumModal({ libraryWide: true, collectionName: 'Night' });
  page.settleFrames();
  page.show('', full);
  context.refreshOpenLooseTracksPage();
  page.settleFrames();
  assert.deepEqual(page.revealed.map(item => item.dataset.trackRowPath), [full[4].path]);
  assert.equal(page.row(full[4].path).classList.contains('album-track-table__row--found'), true);
});

for (const order of [['search', 'clear'], ['clear', 'search']]) {
  test(`owner 2026-12-05: a search cleared at once ends on the full list, never its loading rows (${order.join(' answer, then ')} answer)`, async () => {
    const page = searchClearPage();
    const { context, table } = page;
    const full = Array.from({ length: 3 }, (_unused, index) => looseTrack(index));
    const answers = new Map();
    const requests = [];
    context.fetch = (url) => new Promise((resolve) => {
      const query = new URL(String(url), 'http://localhost').searchParams.get('q') || '';
      requests.push(query);
      answers.set(query ? 'search' : 'clear', () => resolve({ ok: true, status: 200,
        json: async () => ({ library_non_album_tracks: query ? [full[1]] : full }) }));
    });
    const settle = async () => { for (let turn = 0; turn < 40; turn += 1) await Promise.resolve(); page.settleFrames(); };
    // The search's rows were on screen; it is cleared before either list is loaded.
    page.show('night', [full[1]]);
    context.openNonAlbumModal({ libraryWide: true });
    page.settleFrames();
    context.state.view = { query: 'night two' };
    context.refreshOpenLooseTracksPage();
    await settle();
    context.state.view = { query: '' };
    context.refreshOpenLooseTracksPage();
    await settle();
    assert.match(table.innerHTML, /Loading loose tracks/u, 'the cleared list loads');
    for (const answer of order) { answers.get(answer)?.(); await settle(); }

    assert.doesNotMatch(table.innerHTML, /Loading loose tracks/u, 'no placeholder rows are left');
    assert.ok(full.every(track => page.row(track.path)), 'the full list is drawn');
    assert.deepEqual(requests, ['night two', '']);
  });
}

test('owner 2026-12-05: a loading table that no answer redrew is replaced once its list is known', async () => {
  const page = searchClearPage();
  const { context, table } = page;
  const full = Array.from({ length: 3 }, (_unused, index) => looseTrack(index));
  const requests = [];
  context.fetch = async (url) => {
    requests.push(String(url));
    return { ok: true, status: 200, json: async () => ({ library_non_album_tracks: full }) };
  };
  // The answer lands but its redraw does not reach this page (the race the owner hit).
  context.rerenderOpenLibraryNonAlbumModal = () => {};
  context.state.view = { query: '' };
  context.openNonAlbumModal({ libraryWide: true });
  for (let turn = 0; turn < 40; turn += 1) await Promise.resolve();
  page.settleFrames();

  assert.doesNotMatch(table.innerHTML, /Loading loose tracks/u);
  assert.ok(full.every(track => page.row(track.path)));
  assert.equal(requests.length, 1, 'the known list is drawn without asking again');
});

test('the album track table reveals a row centred and clear of the sticky header over it', () => {
  const { context } = loadHelper();
  const header = { getBoundingClientRect: () => ({ bottom: 140 }) };
  const scroller = { scrollTop: 0, scrollHeight: 4000, clientHeight: 400, parentElement: null,
    getBoundingClientRect: () => ({ top: 100, height: 400 }), contains: node => node === header };
  let rowTop = 900;
  const row = { isConnected: true, parentElement: scroller, contains: () => false,
    getBoundingClientRect: () => ({ left: 10, top: rowTop - scroller.scrollTop, height: 40 }) };
  context.getComputedStyle = node => ({ overflowY: node === scroller ? 'auto' : 'visible' });
  context.document.elementFromPoint = (_x, y) => (y < 140 ? header : null);

  context.revealAlbumTrackTableRow(row);
  assert.equal(scroller.scrollTop, 620, 'the row is centred in the visible track area');

  // A short viewport leaves the centred row under the header: it moves down to clear it.
  scroller.scrollTop = 0;
  scroller.getBoundingClientRect = () => ({ top: 100, height: 40 });
  rowTop = 300;
  context.revealAlbumTrackTableRow(row);
  assert.equal(scroller.scrollTop, 160);
  assert.ok(row.getBoundingClientRect().top >= header.getBoundingClientRect().bottom, 'the whole row shows below the header');

  // Revealed again where it already is (a held row's first size report), it ends in the same place.
  context.revealAlbumTrackTableRow(row);
  assert.equal(scroller.scrollTop, 160);
});

// The found loose track ended above the list's top edge when rows above it were drawn after the reveal (their
// estimated 61 px became 45 px): the row is revealed again each time the list's height changes.
function heldRowFixture() {
  const { context } = loadHelper();
  const listeners = new Map();
  const list = { name: 'list' };
  const scroller = { scrollTop: 0, scrollHeight: 4000, clientHeight: 400, parentElement: null, children: [list],
    getBoundingClientRect: () => ({ top: 100, height: 400 }), contains: () => false,
    addEventListener: (type, listener) => listeners.set(type, listener),
    removeEventListener: (type, listener) => { if (listeners.get(type) === listener) listeners.delete(type); } };
  const place = { rowTop: 900 };
  const row = { isConnected: true, parentElement: scroller, contains: () => false,
    getBoundingClientRect: () => ({ left: 10, top: place.rowTop - scroller.scrollTop, height: 40 }) };
  context.getComputedStyle = node => ({ overflowY: node === scroller ? 'auto' : 'visible' });
  context.document.elementFromPoint = () => null;
  const observers = [];
  context.ResizeObserver = class {
    constructor(callback) { this.callback = callback; this.observed = []; this.connected = true; observers.push(this); }
    observe(node) { this.observed.push(node); }
    disconnect() { this.connected = false; }
  };
  const timers = [];
  context.scheduleBrowserTimeout = (callback, delay) => { timers.push({ callback, delay }); return timers.length; };
  const cleared = [];
  context.clearBrowserTimeout = (id) => cleared.push(id);
  return { context, scroller, list, row, place, observers, timers, cleared, listeners };
}

test('a held row is revealed again when rows drawn above it change the height of the list', () => {
  const { context, scroller, list, row, place, observers, timers } = heldRowFixture();
  context.revealAlbumTrackTableRow(row);
  context.keepAlbumTrackTableRowRevealed(row, 2650);
  assert.equal(scroller.scrollTop, 620);
  assert.deepEqual(observers[0].observed, [list], 'the list inside the scroller is watched, not the scroller\'s own box');
  assert.equal(timers[0].delay, 2650);

  // A ResizeObserver reports each watched element once when the watch starts. The row is where its reveal put it,
  // so that first report moves nothing: no second scroll the user could see.
  observers[0].callback();
  assert.equal(scroller.scrollTop, 620, 'the first report leaves the list where the reveal put it');

  // 45 rows above the row drawn at 45 px instead of the estimated 61 px: the row moves 721 px up, out of view.
  place.rowTop -= 721;
  assert.ok(row.getBoundingClientRect().top < 100, 'the row is above the list\'s top edge');
  observers[0].callback();
  assert.equal(scroller.scrollTop, 620 - 721);
  assert.equal(row.getBoundingClientRect().top + 20, 300, 'the row is centred in the list again');
});

test('a held row is let go when the user scrolls, when its time ends, when it leaves the page and when another row is held', () => {
  for (const type of ['wheel', 'touchstart', 'pointerdown', 'keydown']) {
    const { context, scroller, row, place, observers, listeners, cleared } = heldRowFixture();
    context.keepAlbumTrackTableRowRevealed(row, 2650);
    listeners.get(type)();
    assert.equal(observers[0].connected, false, `${type} ends the hold`);
    assert.equal(listeners.size, 0, 'and its listeners go');
    assert.deepEqual(cleared, [1], 'and its timer');
    place.rowTop -= 721;
    assert.equal(scroller.scrollTop, 0, 'the list stays where the user left it');
  }

  const timed = heldRowFixture();
  timed.context.keepAlbumTrackTableRowRevealed(timed.row, 2650);
  timed.timers[0].callback();
  assert.equal(timed.observers[0].connected, false, 'the hold ends with the flash');
  assert.equal(timed.listeners.size, 0);

  const redrawn = heldRowFixture();
  redrawn.context.keepAlbumTrackTableRowRevealed(redrawn.row, 2650);
  redrawn.row.isConnected = false;
  redrawn.observers[0].callback();
  assert.equal(redrawn.observers[0].connected, false, 'a row that left the page is not held');
  assert.equal(redrawn.scroller.scrollTop, 0);

  const replaced = heldRowFixture();
  replaced.context.keepAlbumTrackTableRowRevealed(replaced.row, 2650);
  replaced.context.keepAlbumTrackTableRowRevealed(replaced.row, 1650);
  assert.equal(replaced.observers[0].connected, false, 'the earlier hold ends');
  assert.equal(replaced.observers[1].connected, true);
  assert.equal(replaced.timers[1].delay, 1650);
});

test('a list that does not scroll holds nothing', () => {
  const { context, scroller, row, observers, listeners } = heldRowFixture();
  scroller.scrollHeight = scroller.clientHeight;
  context.keepAlbumTrackTableRowRevealed(row, 2650);
  assert.equal(observers.length, 0);
  assert.equal(listeners.size, 0);
});

for (const mobile of [false, true]) {
  test(`${mobile ? 'phone' : 'desktop'}: a series chosen in the tree closes Loose Tracks in place, as an artist does`, () => {
    const { context } = loadHelper();
    const overlay = new FakeElement('non-album-modal');
    overlay.classList.add(mobile ? 'is-mobile-page' : 'non-album-modal--page');
    const calls = [];
    context.document.querySelector = selector => (selector === '#non-album-modal:not([hidden])' ? overlay : null);
    context.prepareMobileGalleryNavigation = () => { calls.push('in-place'); return true; };
    context.closeNonAlbumModal = () => calls.push('history');
    // A series row, and a Featured In row, carry the series they open; nothing else of an artist's row.
    const seriesLink = { closest: selector => (selector.includes('#sidebar-list [data-sidebar-series]') ? seriesLink : null) };

    context.closeNonAlbumPageOnTreeNavigation({ target: seriesLink });

    assert.deepEqual(calls, ['in-place']);
  });

  test(`${mobile ? 'phone' : 'desktop'}: an artist clicked in the tree closes Loose Tracks in place, never by a Back step`, () => {
    // Owner 2026-11-15: after the collections, clicking an artist dropped its load and showed
    // All Artists; the desktop close stepped history back over the artist's request.
    const { context } = loadHelper();
    const overlay = new FakeElement('non-album-modal');
    overlay.classList.add(mobile ? 'is-mobile-page' : 'non-album-modal--page');
    const calls = [];
    context.document.querySelector = selector => (selector === '#non-album-modal:not([hidden])' ? overlay : null);
    context.prepareMobileGalleryNavigation = () => { calls.push('in-place'); return true; };
    context.closeNonAlbumModal = () => calls.push('history');
    const artistLink = { closest: selector => (selector.includes('[data-sidebar-artist]') ? artistLink : null) };

    context.closeNonAlbumPageOnTreeNavigation({ target: artistLink });

    assert.deepEqual(calls, ['in-place']);
  });
}

for (const mobile of [false, true]) {
  test(`${mobile ? 'phone' : 'desktop'}: the logo closes Loose Tracks in place`, () => {
    // Owner 2026-11-15: the logo selected All artists but left Loose Tracks on screen.
    const { context } = loadHelper();
    const overlay = new FakeElement('non-album-modal');
    overlay.classList.add(mobile ? 'is-mobile-page' : 'non-album-modal--page');
    const calls = [];
    context.document.querySelector = selector => (selector === '#non-album-modal:not([hidden])' ? overlay : null);
    context.prepareMobileGalleryNavigation = () => { calls.push('in-place'); return mobile; };
    context.closeNonAlbumModal = () => calls.push('closed');
    const logo = { closest: selector => (selector.includes('[data-library-home="1"]') ? logo : null) };

    context.closeNonAlbumPageOnTreeNavigation({ target: logo });

    assert.deepEqual(calls, mobile ? ['in-place'] : ['in-place', 'closed']);
  });
}

test('choosing an artist in the tree retires the Loose Tracks page without moving history (FTC-LOOSE-OWNER-002)', () => {
  const { context } = loadHelper();
  const history = [];
  context.window = {
    history: {
      state: { albumHavenNavigationPosition: 4, mobilePages: [{ kind: 'non-album', libraryWide: true, parentPosition: 3 }] },
      go: (delta) => history.push(['go', delta]),
      back: () => history.push(['back']),
      pushState: () => history.push(['push']),
      replaceState: () => history.push(['replace']),
    },
  };
  context.handleGalleryBootstrapPopState = () => history.push(['parent gallery']);
  context.settleDeferredNonAlbumRetry = () => {};
  context.syncLibraryNavigationMode = () => {};
  context.renderSidebar = () => {};
  context.document.addEventListener = () => {};
  context.document.removeEventListener = () => {};
  context.document.querySelectorAll = () => [];
  const overlay = new FakeElement('non-album-modal');
  overlay.hidden = false;
  overlay.querySelector = () => null;
  overlay.classList.toggle = () => {};
  // The desktop page presentation (setNonAlbumPagePresentation) marks it as the page.
  overlay.classList.add('non-album-modal--page');
  context.document.body.appendChild(overlay);
  context.document.querySelector = (selector) => (selector === '#non-album-modal:not([hidden])' && !overlay.hidden ? overlay : null);
  const mobileNavigationPath = path.join(path.dirname(helperPath), 'mobile-navigation.js');
  vm.runInContext(fs.readFileSync(mobileNavigationPath, 'utf8'), context, { filename: mobileNavigationPath });
  context.syncMobilePageShell = () => {};
  // Desktop keeps library-wide Loose Tracks as a history-only page whose parent is the gallery entry before it.
  vm.runInContext("mobilePageState.pages.push({ kind: 'non-album', libraryWide: true, parentPosition: 3 });", context);
  const artistLink = {};

  context.closeNonAlbumPageOnTreeNavigation({
    target: { closest: (selector) => (selector.includes('[data-sidebar-artist]') ? artistLink : null) },
  });

  // A traversal to the gallery entry would land after the artist's own pushState and bring that gallery back over it.
  assert.deepEqual(history, [], 'the artist click owns history; Back from it returns to Loose Tracks');
  assert.equal(overlay.hidden, true, 'Loose Tracks is no longer the page');
  assert.equal(vm.runInContext('mobilePageState.pages.length', context), 0);
});

test('the album menu is whole when it opens: its MusicBrainz entries stand last, and nothing joins it later', () => {
  const { context } = loadHelper();
  context.isMobileClient = () => false;
  context.usesMobilePageLayout = () => false;
  context.buildAlbumMenuMusicBrainzItems = () => ['<button data-album-card-action="musicbrainz-search-album"></button>'];
  context.buildAlbumMenuMusicBrainzInfoItems = (shown) => [
    `<button data-album-card-action="musicbrainz-album-info" data-for="${shown.key}"></button>`];
  // An entry added once the menu is open would move it under the pointer.
  context.appendAlbumMenuMusicBrainzInfoItem = () => assert.fail('the menu takes no entry after it opens');
  const album = { key: 'band::fog signals', album: 'Fog Signals', artist: 'Harbourline',
    tracks: [{ path: 'tok-1' }, { path: 'tok-2' }] };
  context.showAlbumCardContextMenu(10, 10, album);
  const menu = context.document.getElementById('album-card-context-menu');
  assert.equal(menu.hidden, false);
  assert.match(menu.innerHTML, /musicbrainz-search-album.*musicbrainz-album-info" data-for="band::fog signals"><\/button>$/s);
});
