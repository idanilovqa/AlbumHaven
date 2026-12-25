const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');
const { loadPendingProjectionFetch } = require('../helpers/pending-projection-fetch');

const rendererPath = path.join(
  __dirname,
  '..',
  '..',
  '..',
  'music_app',
  'static',
  'js',
  'runtime',
  'utility-renderers-and-actions.js',
);
const rendererSource = fs.readFileSync(rendererPath, 'utf8');
const loaderPath = path.join(
  __dirname,
  '..',
  '..',
  '..',
  'music_app',
  'static',
  'js',
  'runtime',
  'utility-loaders-and-cover-lookup.js',
);
const loaderSource = fs.readFileSync(loaderPath, 'utf8');
const listBuildersPath = path.join(
  __dirname,
  '..',
  '..',
  '..',
  'music_app',
  'static',
  'js',
  'runtime',
  'utility-list-builders.js',
);
const listBuildersSource = fs.readFileSync(listBuildersPath, 'utf8');

// The renderer resolves rows through getAllProblematicItems() and its key indexes (utility-list-builders.js).
// Contexts that do not load that file get the same album + Artist owner union, indexed on each call.
function runProblematicRenderer(context) {
  if (typeof context.getAllProblematicItems !== 'function') {
    context.getAllProblematicItems = () => [
      ...(context.state?.utility?.problematicFiles || []),
      ...(context.state?.utility?.problematicArtistItems || []),
    ];
  }
  if (typeof context.getProblematicItemsByKey !== 'function') {
    context.getProblematicItemsByKey = () => new Map(context.getAllProblematicItems().map(album => [String(album.key), album]));
  }
  if (typeof context.getProblematicListIndex !== 'function') {
    context.getProblematicListIndex = items => new Map(items.map(item => [item.key, item]));
  }
  if (typeof context.problematicServerQuery !== 'function') {
    context.problematicServerQuery = () => ({ q: '', reasons: [], key: '' });
  }
  if (typeof context.findProblematicAlbumHoldingTrack !== 'function') {
    vm.runInContext(listBuildersSource.slice(
      listBuildersSource.indexOf('function findProblematicAlbumHoldingTrack('),
      listBuildersSource.indexOf('function getProblematicAlbumForTrackPath('),
    ), context, { filename: listBuildersPath });
  }
  vm.runInContext(rendererSource, context, { filename: rendererPath });
}

function createDeferred() {
  let resolve;
  const promise = new Promise((resolvePromise) => { resolve = resolvePromise; });
  return { promise, resolve };
}

function loadProblematicLoader(fetch) {
  let now = 0;
  const renders = [];
  const context = {
    Promise,
    fetch,
    window: { performance: { now: () => { now += 5; return now; } } },
    console: { info() {}, error() {} },
    state: {
      utility: {
        activeTab: 'problematic-files',
        problematicFiles: [
          { key: 'album-old', name: 'Old owner', detail_loaded: false },
          { key: 'album-new', name: 'New owner', detail_loaded: false },
        ],
        loaded: true,
        loading: false,
        loadPromise: null,
        detailLoadPromises: {},
        selectedProblematicKey: 'album-old',
        problematicDiagnostics: { summaryLoad: null, detailLoads: {}, lastDetailLoad: null },
      },
    },
    renderUtilityModalContent() {
      renders.push(context.state.utility.selectedProblematicKey);
    },
    // The loaders draw their own tab; here every draw is recorded the same way.
    renderProblematicFilesTab() {
      context.renderUtilityModalContent();
    },
    scheduleBrowserAnimationFrame(callback) {
      callback();
      return 1;
    },
    showToast() {},
  };
  vm.createContext(context);
  loadPendingProjectionFetch(context);
  vm.runInContext(loaderSource, context, { filename: loaderPath });
  return { context, renders };
}

test('problematic-file render scrolls the focused track row into view deterministically', () => {
  const trackPath = 'C:\\Music\\Artist Alpha\\Album Alpha\\18 Late Problem.flac';
  const escapedTrackPath = 'escaped-track-path';
  const cssEscapeCalls = [];
  const selectedAlbum = {
    key: 'album-alpha',
    detail_loaded: true,
  };
  const selectorCalls = [];
  const focusedTrackRow = {
    getBoundingClientRect() {
      return { top: 244, bottom: 276 };
    },
  };
  const focusedTrackMatch = {
    closest(selector) {
      assert.equal(selector, '[role="row"]');
      return focusedTrackRow;
    },
    scrollIntoView() {
      assert.fail('The inner filename element must not own focused-track scrolling.');
    },
  };
  const detail = {
    innerHTML: '',
    scrollTop: 12,
    getBoundingClientRect() {
      return { top: 40, bottom: 200 };
    },
    querySelector(selector) {
      if (selector === 'img[data-gallery-cover-src]') return null;
      selectorCalls.push(selector);
      return selector === `[data-problematic-track-path="${escapedTrackPath}"]`
        ? focusedTrackMatch
        : null;
    },
  };
  const elements = {
    overlay: {},
    list: {
      innerHTML: '',
      scrollTop: 0,
      getBoundingClientRect() { return { top: 0, bottom: 200 }; },
      querySelector(selector) {
        return selector === '.utility-list-item.is-active'
          ? { getBoundingClientRect() { return { top: 20, bottom: 60 }; } }
          : null;
      },
    },
    detail,
    count: { textContent: '' },
    search: { disabled: false, placeholder: '', value: '' },
    problemFilterButton: { disabled: false, hidden: false, setAttribute() {} },
    tabs: [],
  };
  const context = {
    state: {
      utility: {
        activeTab: 'problematic-files',
        focusedTrackPath: trackPath,
        loading: false,
        problemDropdownOpen: false,
        problematicFiles: [selectedAlbum],
        searchQuery: '',
        selectedProblematicKey: 'album-alpha',
        selectedProblemFilters: [],
      },
    },
    getUtilityModalElements() {
      return elements;
    },
    getFilteredProblematicAlbums() {
      return [selectedAlbum];
    },
    renderProblemFilterControls() {},
    getSelectedProblematicAlbumFrom() {
      return selectedAlbum;
    },
    buildProblematicAlbumListItem() {
      return '<button>Album Alpha</button>';
    },
    initializeRepairSelections() {},
    buildProblematicAlbumDetail() {
      return `<div data-problematic-track-path="${trackPath}">Late Problem</div>`;
    },
    cssEscape(value) {
      cssEscapeCalls.push(value);
      return escapedTrackPath;
    },
    async loadProblematicAlbumDetail() {},
  };
  vm.createContext(context);
  runProblematicRenderer(context);

  context.renderProblematicFiles();

  assert.deepEqual(cssEscapeCalls, [trackPath]);
  // The renderer also checks for a retained duplicate review; only track-row lookups are under test.
  assert.deepEqual(
    selectorCalls.filter((selector) => selector.startsWith('[data-problematic-track-path')),
    [`[data-problematic-track-path="${escapedTrackPath}"]`],
  );
  assert.equal(detail.scrollTop, 88);

  detail.scrollTop = 0;
  context.renderProblematicFiles();

  assert.equal(
    detail.scrollTop,
    76,
    'a late summary/detail rerender must keep the requested track row in view',
  );
});

test('rerender leaves a failed problematic album detail in its terminal state', () => {
  const selectedAlbum = {
    key: 'album-alpha',
    detail_loaded: false,
    detail_load_failed: true,
  };
  const loadCalls = [];
  const elements = {
    overlay: {},
    list: { innerHTML: '' },
    detail: { innerHTML: '' },
    count: { textContent: '' },
    search: { disabled: false, placeholder: '', value: '' },
    problemFilterButton: { disabled: false, hidden: false },
    tabs: [],
  };
  const context = {
    state: {
      utility: {
        activeTab: 'problematic-files',
        focusedTrackPath: '',
        loading: false,
        problematicFiles: [selectedAlbum],
        searchQuery: '',
        selectedProblematicKey: 'album-alpha',
        selectedProblemFilters: [],
      },
    },
    getUtilityModalElements() { return elements; },
    getFilteredProblematicAlbums() { return [selectedAlbum]; },
    renderProblemFilterControls() {},
    getSelectedProblematicAlbumFrom() { return selectedAlbum; },
    buildProblematicAlbumListItem() { return '<button>Album Alpha</button>'; },
    loadProblematicAlbumDetail(albumKey) { loadCalls.push(albumKey); },
  };
  context.escapeHtml = value => String(value || '');
  vm.createContext(context);
  vm.runInContext(fs.readFileSync(path.join(path.dirname(rendererPath), 'alert-components.js'), 'utf8'), context);
  runProblematicRenderer(context);

  context.renderProblematicFiles();
  context.renderProblematicFiles();

  assert.deepEqual(loadCalls, []);
  assert.match(elements.detail.innerHTML, /unable to load/i);
  assert.match(elements.detail.innerHTML, /data-on-page-alert="error"/);
});

test('focused-track navigation keeps the matching album selected during a summary refresh', () => {
  const trackPath = 'C:\\Music\\DDT\\Studio Records (Suffix 5)\\05 Track.flac';
  const staleAlbum = { key: 'studio-source', name: 'Studio Records', detail_loaded: true };
  const targetAlbum = {
    key: 'studio-suffix-5',
    name: 'Studio Records (Suffix 5)',
    detail_loaded: true,
    track_paths: [trackPath],
  };
  const elements = {
    overlay: {},
    list: { innerHTML: '', querySelector() { return null; } },
    detail: { innerHTML: '', removeAttribute() {}, querySelector() { return null; } },
    count: { textContent: '' },
    search: { disabled: false, placeholder: '', value: '' },
    problemFilterButton: { disabled: false, hidden: false },
    tabs: [],
  };
  const context = {
    state: {
      utility: {
        activeTab: 'problematic-files',
        deferProblematicAutoSelection: false,
        focusedTrackPath: trackPath,
        loading: false,
        problemDropdownOpen: false,
        problematicFiles: [staleAlbum, targetAlbum],
        searchQuery: '',
        selectedProblematicKey: 'obsolete-before-save',
        selectedProblemFilters: [],
        showRepairedDisplay: true,
      },
    },
    getUtilityModalElements() { return elements; },
    getFilteredProblematicAlbums() { return [staleAlbum, targetAlbum]; },
    renderProblemFilterControls() {},
    getSelectedProblematicAlbumFrom(items) {
      return items.find((item) => item.key === context.state.utility.selectedProblematicKey) || null;
    },
    buildProblematicAlbumListItem(album) { return `<button>${album.name}</button>`; },
    initializeRepairSelections() {},
    buildProblematicAlbumDetail(album) { return `<h2>${album.name}</h2>`; },
    cssEscape(value) { return value; },
    async loadProblematicAlbumDetail() {},
  };
  vm.createContext(context);
  runProblematicRenderer(context);

  context.renderProblematicFiles();

  assert.equal(context.state.utility.selectedProblematicKey, targetAlbum.key);
  assert.match(elements.detail.innerHTML, /Studio Records \(Suffix 5\)/);
});

test('a summary still loading does not replace a missing existing selection', () => {
  const boundedAlbum = { key: 'unrelated', name: 'Unrelated', detail_loaded: false };
  const loadCalls = [];
  const elements = {
    overlay: {},
    list: { innerHTML: '', querySelector() { return null; } },
    detail: { innerHTML: '', removeAttribute() {} },
    count: { textContent: '' },
    search: { disabled: false, placeholder: '', value: '' },
    problemFilterButton: { disabled: false, hidden: false },
    tabs: [],
  };
  const context = {
    state: {
      utility: {
        activeTab: 'problematic-files',
        focusedTrackPath: '',
        // A paged list is never complete; only a load in flight may still bring the selected album.
        loading: true,
        loaded: true,
        problematicFiles: [boundedAlbum],
        problematicFilesComplete: false,
        searchQuery: '',
        selectedProblematicKey: 'edited-source',
        selectedProblemFilters: [],
      },
    },
    getUtilityModalElements() { return elements; },
    getAllProblematicItems() { return [boundedAlbum]; },
    getFilteredProblematicAlbums() { return [boundedAlbum]; },
    renderProblemFilterControls() {},
    getSelectedProblematicAlbumFrom() { return null; },
    buildProblematicAlbumListItem(album, selected) {
      return `<button data-selected="${selected}">${album.name}</button>`;
    },
    loadProblematicAlbumDetail(albumKey) { loadCalls.push(albumKey); },
  };
  vm.createContext(context);
  runProblematicRenderer(context);

  context.renderProblematicFiles();

  assert.equal(context.state.utility.selectedProblematicKey, 'edited-source');
  assert.deepEqual(loadCalls, []);
  assert.match(elements.detail.innerHTML, /Loading problematic albums/);

  context.state.utility.searchQuery = 'art zoyd';
  context.renderProblematicFiles();
  assert.match(elements.detail.innerHTML, /Select an entry from the list to see the details/);
  assert.doesNotMatch(elements.detail.innerHTML, /Loading/);
});

test('optimistic problematic detail shell defers the ordinary loader to its targeted hydration owner', () => {
  const selectedAlbum = {
    key: 'album-new',
    detail_loaded: false,
    detail_loading_deferred: true,
  };
  const loadCalls = [];
  const scrollCalls = [];
  const elements = {
    overlay: {},
    list: {
      innerHTML: '',
      querySelector() {
        return { scrollIntoView: (options) => scrollCalls.push(options) };
      },
    },
    detail: { innerHTML: '' },
    count: { textContent: '' },
    search: { disabled: false, placeholder: '', value: '' },
    problemFilterButton: { disabled: false, hidden: false },
    tabs: [],
  };
  const context = {
    state: {
      utility: {
        activeTab: 'problematic-files',
        focusedTrackPath: 'C:/Music/edited.flac',
        loading: false,
        problematicFiles: [selectedAlbum],
        searchQuery: '',
        selectedProblematicKey: 'album-new',
        selectedProblemFilters: [],
      },
    },
    getUtilityModalElements() { return elements; },
    getFilteredProblematicAlbums() { return [selectedAlbum]; },
    renderProblemFilterControls() {},
    getSelectedProblematicAlbumFrom() { return selectedAlbum; },
    buildProblematicAlbumListItem() { return '<button>New Album</button>'; },
    loadProblematicAlbumDetail(albumKey) { loadCalls.push(albumKey); },
  };
  vm.createContext(context);
  runProblematicRenderer(context);

  context.renderProblematicFiles();

  assert.deepEqual(loadCalls, []);
  assert.equal(scrollCalls.length, 1);
  assert.equal(scrollCalls[0].block, 'nearest');
  assert.match(elements.detail.innerHTML, /Loading selected problematic album/);
});

for (const [name, entityKind, builder] of [
  ['artist', 'artist', 'buildMusicBrainzArtistProblemDetail'],
  ['MusicBrainz album', 'musicbrainz_album', 'buildMusicBrainzAlbumProblemDetail'],
  ['data correction', 'musicbrainz_correction', 'buildMusicBrainzCorrectionProblemDetail'],
  ['CUE sheet', 'cue_sheet', 'buildCueSheetProblemDetail'],
]) {
  test(`a later page of the list leaves an open ${name} detail in place until it reads differently`, () => {
    const entry = (key) => ({
      key, entity_kind: entityKind, musicbrainz_detail: {}, musicbrainz_correction: { corrections: [] },
    });
    const entries = [entry('one')];
    let selected = entries[0];
    let shows = '<table>One identity</table>';
    const nodes = [];
    const detail = {
      get innerHTML() { return nodes.at(-1)?.html || ''; },
      set innerHTML(html) { nodes.push({ html }); },
      get firstElementChild() { return nodes.at(-1) || null; },
    };
    const elements = {
      overlay: {}, list: { innerHTML: '' }, detail, count: { textContent: '' }, tabs: [],
      search: { disabled: false, placeholder: '', value: '' }, problemFilterButton: { disabled: false, hidden: false },
    };
    const context = vm.createContext({
      state: { utility: { activeTab: 'problematic-files', loading: false, problematicFiles: entries, searchQuery: '',
        selectedProblematicKey: 'one', selectedProblemFilters: [] } },
      getUtilityModalElements: () => elements,
      getFilteredProblematicAlbums: () => [...entries],
      renderProblemFilterControls() {},
      getSelectedProblematicAlbumFrom: () => selected,
      buildProblematicAlbumListItem: (item) => `<button>${item.key}</button>`,
      isMusicBrainzAlbumProblem: (item) => item.entity_kind === 'musicbrainz_album',
      isMusicBrainzCorrectionProblem: (item) => item.entity_kind === 'musicbrainz_correction',
      [builder]: () => shows,
    });
    runProblematicRenderer(context);
    context.renderProblematicFiles();
    const opened = detail.firstElementChild;
    assert.match(opened.html, /One identity/);

    entries.push(entry('two'));
    context.renderProblematicFiles();
    assert.match(elements.list.innerHTML, /two/, 'the list shows the page that arrived');
    assert.equal(detail.firstElementChild, opened, 'the table in use is not replaced');

    shows = '<table>Another identity</table>';
    context.renderProblematicFiles();
    assert.match(detail.innerHTML, /Another identity/);

    const changed = detail.firstElementChild;
    selected = entries[1];
    context.renderProblematicFiles();
    assert.notEqual(detail.firstElementChild, changed, 'another entry is always shown anew');
  });
}

test('pending tag mutation preserves list and scroll while scrimming only the affected detail', () => {
  const selectedAlbum = {
    key: 'album-alpha',
    detail_loaded: true,
  };
  let listWrites = 0;
  let navigationOwner = 'problematic-files';
  const ownerWrites = [];
  const dataset = {};
  Object.defineProperty(dataset, 'utilityNavigationOwner', {
    get: () => navigationOwner,
    set: value => { ownerWrites.push(value); navigationOwner = value; },
  });
  let listMarkup = '<button data-problematic-album-key="album-alpha">Album Alpha</button>';
  const list = {
    dataset,
    scrollTop: 237,
    get innerHTML() { return listMarkup; },
    set innerHTML(value) {
      listWrites += 1;
      listMarkup = value;
    },
  };
  const mountedDetail = '<article data-mounted-problematic-detail="album-alpha">Existing album detail</article>';
  const detail = {
    innerHTML: mountedDetail, setAttribute() {}, removeAttribute() {}, classList: { remove() {} },
    querySelector(selector) {
      assert.equal(selector, '.problematic-mutation-overlay');
      return this.innerHTML.includes('class="problematic-mutation-overlay"') ? {} : null;
    },
  };
  const footer = { innerHTML: '<button>Edit Tags</button>' };
  const elements = {
    overlay: { setAttribute() {} },
    list,
    detail,
    footer,
    count: { textContent: '1' },
    search: { disabled: false, placeholder: '', value: '' },
    problemFilterButton: { disabled: false, hidden: false, setAttribute() {} },
    tabs: [],
  };
  const context = {
    state: {
      utility: {
        activeTab: 'problematic-files',
        focusedTrackPath: '',
        loading: false,
        problematicFiles: [selectedAlbum],
        problematicMutation: {
          taskId: 'task-17',
          albumKey: 'album-alpha',
          priorScrollTop: 237,
        },
        searchQuery: '',
        selectedProblematicKey: 'album-alpha',
        selectedProblemFilters: [],
      },
    },
    getUtilityModalElements() { return elements; },
    getFilteredProblematicAlbums() { return [selectedAlbum]; },
    renderProblemFilterControls() {},
    getSelectedProblematicAlbumFrom() { return selectedAlbum; },
    buildProblematicAlbumListItem() { return '<button>replacement</button>'; },
    initializeRepairSelections() {},
    buildProblematicAlbumDetail() { return '<div>normal detail</div>'; },
  };
  vm.createContext(context);
  runProblematicRenderer(context);

  context.renderUtilityModalContent();
  context.renderUtilityModalContent();
  assert.deepEqual(ownerWrites, [], 'repeated detail-only renders must not rewrite the list owner attribute');

  assert.equal(listWrites, 0);
  assert.equal(list.scrollTop, 237);
  assert.equal(footer.innerHTML, '<button>Edit Tags</button>');
  assert.match(detail.innerHTML, /data-mounted-problematic-detail="album-alpha"/);
  assert.match(detail.innerHTML, /Existing album detail/);
  assert.equal((detail.innerHTML.match(/problematic-mutation-overlay/g) || []).length, 1);
  assert.equal((detail.innerHTML.match(/problematic-mutation-spinner/g) || []).length, 1);
  assert.match(detail.innerHTML, /Hold on\. Your changes are being applied/);
  assert.doesNotMatch(detail.innerHTML, /card|progress|next selection|helper/i);
  context.renderUtilityAppearance = () => {};
  context.state.utility.activeTab = 'appearance';
  context.renderUtilityModalContent();
  context.renderUtilityModalContent();
  assert.deepEqual(ownerWrites, ['appearance'], 'a real owner change must still be published exactly once');
  context.renderUtilityLogHistory = () => {};
  context.state.utility.activeTab = 'log-history';
  context.renderUtilityModalContent();
  assert.deepEqual(ownerWrites, ['appearance'], 'Log History retains its own navigation-owner boundary');
});

test('a removed mutation owner releases its scrim to no selection, with the list where it was', async () => {
  const previous = { key: 'album-previous', name: 'Previous', detail_loaded: false };
  const next = { key: 'album-next', name: 'Next', detail_loaded: true };
  const list = { innerHTML: '', scrollTop: 237, querySelector() { return null; } };
  const detail = {
    innerHTML: '',
    classList: { remove() {} },
    setAttribute() {},
    removeAttribute() {},
    querySelector() { return null; },
  };
  const elements = {
    overlay: { setAttribute() {} },
    list,
    detail,
    footer: { innerHTML: '<button>Edit Tags</button>' },
    count: { textContent: '' },
    search: { disabled: false, placeholder: '', value: '' },
    problemFilterButton: { disabled: false, hidden: false, setAttribute() {} },
    tabs: [],
  };
  const context = {
    console,
    state: {
      utility: {
        activeTab: 'problematic-files',
        focusedTrackPath: '',
        loading: false,
        problematicFiles: [previous, next],
        problematicMutation: {
          taskId: 'task-remove',
          albumKey: 'album-removed',
          priorScrollTop: 237,
        },
        searchQuery: '',
        selectedProblematicKey: 'album-removed',
        selectedProblemFilters: [],
      },
    },
    getUtilityModalElements() { return elements; },
    getFilteredProblematicAlbums() { return context.state.utility.problematicFiles; },
    renderProblemFilterControls() {},
    getSelectedProblematicAlbumFrom(items) {
      return items.find((item) => item.key === context.state.utility.selectedProblematicKey) || null;
    },
    buildProblematicAlbumListItem(album) { return `<button>${album.name}</button>`; },
    initializeRepairSelections() {},
    buildProblematicAlbumDetail(album) { return `<div>Hydrated ${album.name}</div>`; },
    async loadProblematicAlbumDetail(key) {
      assert.fail(`no other album's detail loads in its place (${key})`);
    },
  };
  vm.createContext(context);
  vm.runInContext(listBuildersSource, context, { filename: listBuildersPath });
  Object.assign(context, {
    getFilteredProblematicAlbums() { return context.state.utility.problematicFiles; },
    renderProblemFilterControls() {},
    getSelectedProblematicAlbumFrom(items) {
      return items.find((item) => item.key === context.state.utility.selectedProblematicKey) || null;
    },
    buildProblematicAlbumListItem(album) { return `<button>${album.name}</button>`; },
    initializeRepairSelections() {},
    buildProblematicAlbumDetail(album) { return `<div>Hydrated ${album.name}</div>`; },
  });
  runProblematicRenderer(context);

  context.renderProblematicFiles();
  assert.match(detail.innerHTML, /Hold on\. Your changes are being applied/);

  await context.settleProblematicSaveTaskMutation('task-remove', { reconcileSelection: true });

  assert.equal(context.state.utility.problematicMutation, null);
  assert.equal(context.state.utility.selectedProblematicKey, '');
  assert.match(detail.innerHTML, /Select an entry from the list to see the details/);
  assert.doesNotMatch(detail.innerHTML, /Hold on|Hydrated/);
  assert.equal(list.scrollTop, 237);
  // A later render (a list refresh) still selects nothing.
  context.renderProblematicFiles();
  assert.equal(context.state.utility.selectedProblematicKey, '');
  assert.match(detail.innerHTML, /Select an entry from the list to see the details/);
});

test('late Problematic detail responses are discarded after a newer selection owns the pane', async () => {
  const oldPayload = createDeferred();
  const requestedUrls = [];
  const { context, renders } = loadProblematicLoader(async (url) => {
    requestedUrls.push(String(url));
    if (String(url).includes('album-old')) {
      return { ok: true, status: 200, json: () => oldPayload.promise };
    }
    return {
      ok: true,
      status: 200,
      async json() {
        return {
          key: 'album-new',
          name: 'Fresh new owner',
          detail_loaded: true,
          tracks: [],
          repair_preview_rows: [],
          track_problem_rows: [],
          problematic_track_paths: [],
        };
      },
    };
  });

  const oldLoad = context.loadProblematicAlbumDetail('album-old');
  await Promise.resolve();
  context.state.utility.selectedProblematicKey = 'album-new';
  const newLoad = context.loadProblematicAlbumDetail('album-new');
  await newLoad;
  oldPayload.resolve({
    key: 'album-old',
    name: 'Late old owner',
    detail_loaded: true,
    tracks: [],
    repair_preview_rows: [],
    track_problem_rows: [],
    problematic_track_paths: [],
  });
  assert.equal(await oldLoad, null);

  assert.deepEqual(requestedUrls, [
    '/utilities/problematic-files/detail?album_key=album-old',
    '/utilities/problematic-files/detail?album_key=album-new',
  ]);
  assert.equal(context.state.utility.problematicFiles[0].name, 'Old owner');
  assert.equal(context.state.utility.problematicFiles[0].detail_loaded, false);
  assert.equal(context.state.utility.problematicFiles[1].name, 'Fresh new owner');
  assert.deepEqual(renders, ['album-new']);
});

function renderFocusedAlbumWithGeometry({
  deferAnimationFrame = true,
  detailBottom,
  initialDetailScrollTop,
  initialScrollTop,
  initialLayoutReady = true,
  listBottom,
  quantizeScrollTop = false,
  resetScrollOnInnerHTML = false,
  rowBottom,
  trackBottom,
}) {
  const trackPath = 'C:\\Music\\Artist Alpha\\Album Alpha\\18 Late Problem.flac';
  const selectedAlbum = {
    key: 'album-alpha',
    detail_loaded: true,
  };
  const scrollCalls = [];
  const activeAlbumRow = {
    getBoundingClientRect() {
      return layoutReady
        ? { top: rowBottom - 60, bottom: rowBottom, height: 60 }
        : { top: 0, bottom: 0, height: 0 };
    },
    scrollIntoView(options) {
      scrollCalls.push({ target: 'album', options });
    },
  };
  let currentScrollTop = initialScrollTop;
  let currentDetailScrollTop = initialDetailScrollTop;
  let layoutReady = initialLayoutReady;
  let listInnerHTML = '';
  const scheduledAnimationFrames = [];
  const inputListeners = new Map();
  const list = {
    get innerHTML() {
      return listInnerHTML;
    },
    set innerHTML(value) {
      listInnerHTML = value;
      if (resetScrollOnInnerHTML) currentScrollTop = 0;
    },
    get scrollTop() {
      return currentScrollTop;
    },
    set scrollTop(value) {
      currentScrollTop = quantizeScrollTop ? Math.floor(value) : value;
    },
    getBoundingClientRect() {
      return layoutReady
        ? { top: listBottom - 200, bottom: listBottom, height: 200 }
        : { top: 0, bottom: 0, height: 0 };
    },
    querySelector(selector) {
      return selector === '.utility-list-item.is-active' ? activeAlbumRow : null;
    },
  };
  const focusedTrackRow = {
    getBoundingClientRect() {
      return layoutReady
        ? { top: trackBottom - 32, bottom: trackBottom, height: 32 }
        : { top: 0, bottom: 0, height: 0 };
    },
  };
  const focusedTrackMatch = {
    closest(selector) {
      assert.equal(selector, '[role="row"]');
      return focusedTrackRow;
    },
    scrollIntoView() {
      assert.fail('The inner filename element must not own focused-track scrolling.');
    },
  };
  const detail = {
    innerHTML: '',
    get scrollTop() {
      return currentDetailScrollTop;
    },
    set scrollTop(value) {
      currentDetailScrollTop = value;
    },
    getBoundingClientRect() {
      return layoutReady
        ? { top: detailBottom - 200, bottom: detailBottom, height: 200 }
        : { top: 0, bottom: 0, height: 0 };
    },
    querySelector(selector) {
      return selector === '[data-problematic-track-path="escaped-track-path"]'
        ? focusedTrackMatch
        : null;
    },
  };
  for (const container of [list, detail]) {
    const listeners = new Map();
    inputListeners.set(container, listeners);
    container.addEventListener = (type, listener) => {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(listener);
    };
  }
  const elements = {
    overlay: {},
    list,
    detail,
    count: { textContent: '' },
    search: { disabled: false, placeholder: '', value: '' },
    problemFilterButton: { disabled: false, hidden: false },
    tabs: [],
  };
  const context = {
    state: {
      utility: {
        activeTab: 'problematic-files',
        focusedTrackPath: trackPath,
        loading: false,
        problemDropdownOpen: false,
        problematicFiles: [selectedAlbum],
        searchQuery: '',
        selectedProblematicKey: 'album-alpha',
        selectedProblemFilters: [],
      },
    },
    getUtilityModalElements() {
      return elements;
    },
    getFilteredProblematicAlbums() {
      return [selectedAlbum];
    },
    renderProblemFilterControls() {},
    getSelectedProblematicAlbumFrom() {
      return selectedAlbum;
    },
    buildProblematicAlbumListItem() {
      return '<button class="utility-list-item is-active">Album Alpha</button>';
    },
    initializeRepairSelections() {},
    buildProblematicAlbumDetail() {
      return `<div data-problematic-track-path="${trackPath}">Late Problem</div>`;
    },
    cssEscape() {
      return 'escaped-track-path';
    },
    scheduleBrowserAnimationFrame(callback) {
      if (deferAnimationFrame) {
        scheduledAnimationFrames.push(callback);
        return scheduledAnimationFrames.length;
      }
      callback();
      return 1;
    },
    async loadProblematicAlbumDetail() {},
  };
  vm.createContext(context);
  runProblematicRenderer(context);

  context.renderProblematicFiles();

  return {
    context,
    detail,
    input(containerName, type, properties = {}) {
      const container = containerName === 'list' ? list : detail;
      for (const listener of inputListeners.get(container).get(type) || []) {
        listener({ type, target: container, ...properties });
      }
    },
    flushAnimationFrame({ makeLayoutReady = true } = {}) {
      if (makeLayoutReady) layoutReady = true;
      scheduledAnimationFrames.shift()?.();
    },
    list,
    scrollCalls,
  };
}

for (const [container, type, properties] of [
  ['list', 'wheel', { deltaY: 50 }], ['detail', 'wheel', { deltaY: -50 }],
  ['detail', 'touchmove', {}], ['detail', 'pointerdown', { button: 0 }],
  ['detail', 'keydown', { key: 'PageDown' }], ['list', 'keydown', { key: 'Home' }],
]) {
  test(`focused problematic navigation yields to user ${container} ${type} across queued layout and rerenders`, () => {
    const rendered = renderFocusedAlbumWithGeometry({ detailBottom: 240, listBottom: 300,
      initialDetailScrollTop: 0, initialScrollTop: 0, initialLayoutReady: false,
      rowBottom: 320, trackBottom: 260 });
    const requested = rendered.context.state.utility.focusedTrackPath;
    rendered.input(container, type, properties);
    assert.equal(rendered.context.state.utility.focusedTrackPath, '');
    rendered.list.scrollTop = 180; rendered.detail.scrollTop = 250;
    const attempts = rendered.scrollCalls.length;
    rendered.flushAnimationFrame();
    rendered.context.renderProblematicFiles();
    assert.equal(rendered.scrollCalls.length, attempts, 'old request must not pull either viewport back');
    assert.equal(rendered.list.scrollTop, 180);
    assert.equal(rendered.detail.scrollTop, 250);
    rendered.context.state.utility.focusedTrackPath = requested;
    rendered.context.renderProblematicFiles();
    assert.ok(rendered.scrollCalls.length > attempts, 'a later explicit navigation owns a new request');
  });
}

for (const [type, properties] of [
  ['scroll', {}], ['pointerdown', { button: 0, target: { closest: () => null } }],
  ['keydown', { key: 'PageDown', target: { closest: () => ({ tagName: 'INPUT' }) } }],
  ['keydown', { key: ' ', target: { closest: () => ({ tagName: 'BUTTON' }) } }],
  ['keydown', { key: 'Tab' }], ['wheel', { deltaY: 0, deltaX: 0 }],
]) {
  test(`focused problematic navigation retains deferred ownership for non-scroll input ${type} ${properties.key || ''}`, () => {
    const rendered = renderFocusedAlbumWithGeometry({ detailBottom: 240, listBottom: 300,
      initialDetailScrollTop: 0, initialScrollTop: 0, initialLayoutReady: false,
      rowBottom: 320, trackBottom: 260 });
    const requested = rendered.context.state.utility.focusedTrackPath;
    rendered.input('detail', type, properties);
    assert.equal(rendered.context.state.utility.focusedTrackPath, requested);
    rendered.flushAnimationFrame();
    assert.equal(rendered.detail.scrollTop, 20);
    assert.equal(rendered.list.scrollTop, 20);
  });
}

function assertNearestAlbumScrollCall(scrollCalls) {
  assert.equal(scrollCalls.length, 1);
  assert.equal(scrollCalls[0]?.target, 'album');
  assert.equal(scrollCalls[0]?.options?.block, 'nearest');
}

test('problematic-file render corrects a focused album row still clipped after nearest scrolling', () => {
  const { detail, list, scrollCalls } = renderFocusedAlbumWithGeometry({
    detailBottom: 240,
    initialDetailScrollTop: 36,
    initialScrollTop: 182,
    listBottom: 300,
    rowBottom: 320,
    trackBottom: 260,
  });

  assertNearestAlbumScrollCall(scrollCalls);
  assert.equal(list.scrollTop, 202);
  assert.equal(detail.scrollTop, 56);
});

test('problematic-file render rounds a fractional focused-album clip up to one scroll pixel', () => {
  const { detail, list, scrollCalls } = renderFocusedAlbumWithGeometry({
    detailBottom: 700,
    initialDetailScrollTop: 37,
    initialScrollTop: 182,
    listBottom: 901.390625,
    quantizeScrollTop: true,
    rowBottom: 901.59375,
    trackBottom: 700.203125,
  });

  assertNearestAlbumScrollCall(scrollCalls);
  assert.equal(list.scrollTop, 183);
  assert.equal(detail.scrollTop, 38);
});

test('problematic-file render corrects focused navigation after layout and retains it for late rerenders', () => {
  const rendered = renderFocusedAlbumWithGeometry({
    deferAnimationFrame: true,
    detailBottom: 240,
    initialDetailScrollTop: 0,
    initialLayoutReady: false,
    initialScrollTop: 0,
    listBottom: 300,
    rowBottom: 320,
    trackBottom: 260,
  });

  assert.equal(rendered.list.scrollTop, 0);
  assert.notEqual(rendered.context.state.utility.focusedTrackPath, '');

  rendered.flushAnimationFrame({ makeLayoutReady: false });

  assert.equal(rendered.list.scrollTop, 0);
  assert.notEqual(rendered.context.state.utility.focusedTrackPath, '');

  rendered.flushAnimationFrame();

  assert.equal(rendered.list.scrollTop, 20);
  assert.equal(rendered.detail.scrollTop, 20);
  assert.notEqual(rendered.context.state.utility.focusedTrackPath, '');
});

test('problematic-file render preserves the selected album viewport across a late rerender', () => {
  const rendered = renderFocusedAlbumWithGeometry({
    detailBottom: 240,
    initialDetailScrollTop: 0,
    initialScrollTop: 0,
    listBottom: 300,
    resetScrollOnInnerHTML: true,
    rowBottom: 280,
    trackBottom: 220,
  });

  rendered.context.state.utility.focusedTrackPath = '';
  rendered.list.scrollTop = 182;

  rendered.context.renderProblematicFiles();

  assert.equal(rendered.list.scrollTop, 182);
});

for (const withLoadingRefresh of [false, true]) {
test(`problematic-file render preserves owned mutation scroll geometry across a late ${withLoadingRefresh ? 'loading refresh' : 'rerender'}`, () => {
  const selectedAlbum = {
    key: 'album-previous',
    name: 'Album Previous',
    detail_loaded: true,
  };
  let currentScrollTop = 1335;
  let listHtml = '<button>Album Previous</button>';
  let naturalContentHeight = 1456;
  let retainedNode = {
    style: { height: '79px' },
    matches(selector) {
      return selector === '[data-problematic-scroll-retainer]';
    },
  };
  const originalRetainedNode = retainedNode;
  const clampScrollTop = (value) => Math.min(
    Number(value),
    Math.max(0, naturalContentHeight + (retainedNode ? 79 : 0) - 200),
  );
  const list = {
    get innerHTML() {
      return listHtml;
    },
    set innerHTML(value) {
      listHtml = value;
      naturalContentHeight = value.includes('Loading...') ? 40 : 1456;
      retainedNode = null;
      currentScrollTop = clampScrollTop(currentScrollTop);
    },
    get scrollTop() {
      return currentScrollTop;
    },
    set scrollTop(value) {
      currentScrollTop = clampScrollTop(value);
    },
    querySelector(selector) {
      return retainedNode?.matches(selector) ? retainedNode : null;
    },
    appendChild(node) {
      retainedNode = node;
      return node;
    },
  };
  const elements = {
    overlay: {},
    list,
    detail: {
      innerHTML: '',
      removeAttribute() {},
    },
    count: { textContent: '' },
    search: { disabled: false, placeholder: '', value: '' },
    problemFilterButton: { disabled: false, hidden: false },
    tabs: [],
  };
  const context = {
    state: {
      utility: {
        activeTab: 'problematic-files',
        focusedTrackPath: '',
        loaded: true,
        loading: false,
        problematicFiles: [selectedAlbum],
        searchQuery: '',
        selectedProblematicKey: selectedAlbum.key,
        selectedProblemFilters: [],
      },
    },
    getUtilityModalElements() { return elements; },
    getFilteredProblematicAlbums() { return [selectedAlbum]; },
    renderProblemFilterControls() {},
    getSelectedProblematicAlbumFrom() { return selectedAlbum; },
    buildProblematicAlbumListItem() { return '<button>Album Previous</button>'; },
    initializeRepairSelections() {},
    buildProblematicAlbumDetail() { return '<h2>Album Previous</h2>'; },
    async loadProblematicAlbumDetail() {},
  };
  vm.createContext(context);
  runProblematicRenderer(context);

  if (withLoadingRefresh) {
    context.state.utility.loading = true;
    context.renderProblematicFiles();
    context.state.utility.loading = false;
  }
  context.renderProblematicFiles();

  assert.equal(retainedNode, originalRetainedNode, 'the owned scroll geometry must survive list replacement');
  assert.equal(list.scrollTop, 1335, 'the late render must restore the mutation-owned scroll position');
});
}

test('empty scoped log history renders its captured console and keeps export explicit', () => {
  const elements = {
    overlay: {},
    list: { innerHTML: '', dataset: {}, replaceChildren() {}, querySelectorAll: () => [] },
    detail: { innerHTML: '' },
    count: { textContent: '' },
    search: { disabled: false, placeholder: '', value: '' },
    // The shared field button still carries the Problematic Files filter's active state.
    problemFilterButton: { disabled: false, hidden: false, attributes: { 'data-indicator': 'dot' }, setAttribute(name, value) { this.attributes[name] = value; }, classList: new Set(['is-active']) },
    problemFilterMenu: { hidden: false },
    problemFilterChips: { innerHTML: 'old chips' },
    sidebarLabel: { textContent: '' },
    tabs: [],
  };
  elements.problemFilterButton.classList.remove = elements.problemFilterButton.classList.delete;
  const context = {
    state: {
      utility: {
        activeTab: 'log-history',
        logHistory: [],
        logHistoryLoading: false,
        allowedActions: { 'library.logs.read': true, 'library.logs.export': true },
        selectedLogHistoryId: '',
      },
    },
    getUtilityModalElements() {
      return elements;
    },
    buildUtilityLogHistoryListItem() {
      return '';
    },
    buildUtilityLogHistoryDetail() {
      return '';
    },
  };
  vm.createContext(context);
  // The page's Refresh and export actions live in the Settings dialog's shared footer.
  const footer = { innerHTML: '', hidden: true, contains: () => false, querySelector: () => null, addEventListener() {}, removeEventListener() {} };
  context.document = { activeElement: null, getElementById: id => (id === 'utility-modal-footer' ? footer : null) };
  context.window = { EditorPage: require(path.resolve(path.dirname(rendererPath), '../editor-page.js')) };
  context.URLSearchParams = URLSearchParams;
  context.escapeHtml = value => String(value ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('"', '&quot;');
  vm.runInContext(fs.readFileSync(path.resolve(path.dirname(rendererPath), '../button-component.js'), 'utf8'), context);
  for (const file of ['utility-log-history-query.js', 'utility-log-history-ui.js']) {
    vm.runInContext(fs.readFileSync(path.join(path.dirname(rendererPath), file), 'utf8'), context);
  }
  runProblematicRenderer(context);
  context.renderUtilityLogHistory();
  assert.equal(elements.problemFilterButton.classList.has('is-active'), false, 'the Period button is not a selected PF filter');
  assert.equal(elements.problemFilterButton.attributes['data-indicator'], 'none', 'the Period button shows no filter dot');
  assert.match(elements.detail.innerHTML, /No events in this snapshot/);
  assert.match(elements.detail.innerHTML, /Recent activity/);
  assert.equal(elements.count.textContent, '0');
  assert.doesNotMatch(
    elements.detail.innerHTML,
    /session-only|lost on reload/i,
  );
  assert.match(elements.detail.innerHTML, /data-log-history-action="export-draft"/);
  assert.match(elements.detail.innerHTML, />Export all logs</);
  assert.doesNotMatch(elements.detail.innerHTML, /data-log-history-action="(?:refresh|export-current)"/, 'page actions are not at the end of the log');
  assert.equal(footer.hidden, false);
  assert.match(footer.innerHTML, /data-log-history-action="refresh"[^>]*>\s*<span class="ui-button__content">Refresh</);
  assert.doesNotMatch(footer.innerHTML, /data-background-(?:reset|retry|cancel|save)/, 'Log History has no Reset, Try again, Cancel or Save');
  const exportCurrent = footer.innerHTML.match(/<button[^>]*data-log-history-action="export-current"[^>]*>/)?.[0];
  assert.ok(exportCurrent);
  assert.match(exportCurrent, /\bdisabled(?:="[^"]*")?(?:\s|>)/);
});

for (const focused of [true, false]) {
  test(`a summary refresh that moves the selected album ${focused ? 'reveals it during track navigation' : 'keeps the user scroll position'}`, () => {
    const trackPath = 'C:\Music\DDT\Studio Records\01 Track.flac';
    const target = { key: 'studio', name: 'Studio Records', detail_loaded: true, track_paths: [trackPath] };
    const others = Array.from({ length: 60 }, (_, index) => ({ key: `album-${index}`, name: `Album ${index}` }));
    let items = [...others.slice(0, 50), target];
    const reveals = [];
    const elements = {
      overlay: {},
      list: { innerHTML: '', querySelector() { return null; } },
      detail: { innerHTML: '', removeAttribute() {}, querySelector() { return null; } },
      count: { textContent: '' },
      search: { disabled: false, placeholder: '', value: '' },
      problemFilterButton: { disabled: false, hidden: false },
      tabs: [],
    };
    const context = {
      window: { ProblematicFilesVirtualList: { create() {
        return { render() {}, reveal(key) { reveals.push(key); }, dispose() {} };
      } } },
      state: {
        utility: {
          activeTab: 'problematic-files',
          focusedTrackPath: focused ? trackPath : '',
          loading: false,
          problemDropdownOpen: false,
          problematicFiles: items,
          searchQuery: '',
          selectedProblematicKey: 'studio',
          selectedProblemFilters: [],
          showRepairedDisplay: true,
        },
      },
      getUtilityModalElements() { return elements; },
      getFilteredProblematicAlbums() { return items; },
      renderProblemFilterControls() {},
      getSelectedProblematicAlbumFrom(list) { return list.find((item) => item.key === 'studio') || null; },
      buildProblematicAlbumListItem(album) { return `<button>${album.name}</button>`; },
      initializeRepairSelections() {},
      buildProblematicAlbumDetail(album) { return `<h2>${album.name}</h2>`; },
      cssEscape(value) { return value; },
      async loadProblematicAlbumDetail() {},
    };
    vm.createContext(context);
    runProblematicRenderer(context);

    context.renderProblematicFiles();
    reveals.length = 0;
    // The complete list moves the pinned target from the page tail to its sorted place.
    items = [...others.slice(0, 30), target, ...others.slice(30)];
    context.state.utility.problematicFiles = items;
    context.renderProblematicFiles();

    assert.deepEqual(reveals, focused ? ['studio'] : []);
  });
}

test('a selected album that leaves the list leaves nothing selected and the list where it was', () => {
  const albums = ['album-1', 'album-2', 'album-3', 'album-4'].map((key) => ({ key, name: key, detail_loaded: true }));
  const virtualRenders = [];
  const reveals = [];
  const elements = {
    overlay: {},
    list: { innerHTML: '', scrollTop: 340, querySelector() { return null; } },
    detail: { innerHTML: '', removeAttribute() {} },
    count: { textContent: '' },
    search: { disabled: false, placeholder: '', value: '' },
    problemFilterButton: { disabled: false, hidden: false },
    tabs: [],
  };
  const context = {
    window: {
      ProblematicFilesVirtualList: {
        create() {
          return {
            render(items, key) { virtualRenders.push({ keys: items.map((item) => item.key), key }); },
            reveal(key) { reveals.push(key); },
            dispose() {},
          };
        },
      },
    },
    state: {
      utility: {
        activeTab: 'problematic-files',
        focusedTrackPath: '',
        loading: false,
        loaded: true,
        problematicFiles: albums,
        searchQuery: '',
        selectedProblematicKey: '',
        selectedProblemFilters: [],
      },
    },
    getUtilityModalElements() { return elements; },
    getFilteredProblematicAlbums() { return context.state.utility.problematicFiles; },
    renderProblemFilterControls() {},
    getSelectedProblematicAlbumFrom(items) {
      return items.find((item) => item.key === context.state.utility.selectedProblematicKey) || null;
    },
    buildProblematicAlbumListItem(album) { return `<button>${album.name}</button>`; },
    initializeRepairSelections() {},
    buildProblematicAlbumDetail(album) { return `<h2>${album.name}</h2>`; },
    clearProblematicSelection() {
      context.state.utility.selectedProblematicKey = '';
      context.state.utility.problematicSelectionCleared = true;
    },
  };
  vm.createContext(context);
  runProblematicRenderer(context);

  // A freshly opened list selects its first album.
  context.renderProblematicFiles();
  assert.equal(context.state.utility.selectedProblematicKey, 'album-1');

  // The user picks an album mid-list; a refresh then drops it (its problem is fixed elsewhere).
  context.state.utility.selectedProblematicKey = 'album-3';
  context.state.utility.problematicFiles = albums.filter((album) => album.key !== 'album-3');
  context.renderProblematicFiles();

  assert.equal(context.state.utility.selectedProblematicKey, '', 'no other album is selected in its place');
  assert.match(elements.detail.innerHTML, /Select an entry from the list to see the details/);
  assert.deepEqual(virtualRenders.at(-1), { keys: ['album-1', 'album-2', 'album-4'], key: '' },
    'the list keeps its rows and selects none, so it is not scrolled to another album');
  assert.deepEqual(reveals, []);
  assert.equal(elements.list.scrollTop, 340);

  // Later renders keep nothing selected.
  context.renderProblematicFiles();
  assert.equal(context.state.utility.selectedProblematicKey, '');
});

// What the list shows after its last row, and what a draw asks for, for a given paging state.
function renderPagedProblematicList(utility, { rows = 3 } = {}) {
  const items = Array.from({ length: rows }, (_, index) => ({ key: `album-${index}`, name: `Album ${index}`, detail_loaded: true }));
  const seen = { footers: [], nearEnd: null, pageRequests: [] };
  const elements = {
    overlay: {},
    list: { innerHTML: '', querySelector() { return null; } },
    detail: { innerHTML: '', removeAttribute() {}, querySelector() { return null; } },
    count: { textContent: '' },
    search: { disabled: false, placeholder: '', value: '' },
    problemFilterButton: { disabled: false, hidden: false },
    tabs: [],
  };
  const context = {
    window: { ProblematicFilesVirtualList: { create({ onNearEnd }) {
      seen.nearEnd = onNearEnd;
      return { render(_items, _key, { footer }) { seen.footers.push(footer); }, reveal() {}, dispose() {} };
    } } },
    state: {
      utility: {
        activeTab: 'problematic-files',
        focusedTrackPath: '',
        loading: false,
        problemDropdownOpen: false,
        problematicFiles: items,
        searchQuery: '',
        selectedProblematicKey: items[0]?.key || '',
        selectedProblemFilters: [],
        showRepairedDisplay: true,
        ...utility,
      },
    },
    getUtilityModalElements() { return elements; },
    getFilteredProblematicAlbums() { return items; },
    renderProblemFilterControls() {},
    getSelectedProblematicAlbumFrom(list) { return list[0] || null; },
    buildProblematicAlbumListItem(album) { return `<button>${album.name}</button>`; },
    initializeRepairSelections() {},
    buildProblematicAlbumDetail(album) { return `<h2>${album.name}</h2>`; },
    buildOnPageAlertHtml({ title, message }) { return `<div role="alert">${title}: ${message}</div>`; },
    cssEscape(value) { return value; },
    async loadProblematicAlbumDetail() {},
    loadNextProblematicFilesPage() { seen.pageRequests.push('albums'); },
    loadNextProblematicArtistPage() { seen.pageRequests.push('artists'); },
    loadNextProblematicServerSearchPage() { seen.pageRequests.push('search'); },
  };
  vm.createContext(context);
  runProblematicRenderer(context);
  context.renderProblematicFiles();
  return { context, elements, seen };
}

test('the list says Loading more results under its last row while a page is still to come', () => {
  const { seen } = renderPagedProblematicList({ problematicArtistHasMore: true });
  assert.deepEqual(seen.footers, ['Loading more results…']);
});

test('after a failed page the list says so under its last row instead of Loading more results', () => {
  for (const more of [{ problematicArtistHasMore: true }, { problematicHasMore: true }]) {
    const { seen, elements } = renderPagedProblematicList({ ...more, problematicPageLoadFailed: true });
    assert.deepEqual(seen.footers, ['Unable to load problematic albums.'], JSON.stringify(more));
    assert.doesNotMatch(elements.detail.innerHTML, /Problematic Files unavailable/, 'the open album stays shown');
  }
});

test('after a failed page a draw at the end of the list asks for nothing; a scroll there asks once', () => {
  const { seen } = renderPagedProblematicList({ problematicArtistHasMore: true, problematicHasMore: true, problematicPageLoadFailed: true });

  seen.nearEnd({ scrolled: false });
  seen.nearEnd();
  assert.deepEqual(seen.pageRequests, [], 'a render at the end of the list does not ask a failed page again');

  seen.nearEnd({ scrolled: true });
  assert.deepEqual(seen.pageRequests, ['albums', 'artists'], 'the scroll asks each owner once');
});

test('without a failed page the end of the list asks for the next pages however it was reached', () => {
  const { seen } = renderPagedProblematicList({ problematicArtistHasMore: true, problematicHasMore: true });
  seen.nearEnd({ scrolled: false });
  assert.deepEqual(seen.pageRequests, ['albums', 'artists']);
});

test('a list with no rows whose page failed shows the first page\'s failure and asks for nothing on any draw', () => {
  const { context, elements, seen } = renderPagedProblematicList(
    { problematicHasMore: true, problematicPageLoadFailed: true, problematicFiles: [] }, { rows: 0 });
  context.renderProblematicFiles();
  context.renderProblematicFiles();

  assert.deepEqual(seen.pageRequests, [], 'three draws, no request');
  assert.match(elements.list.innerHTML, /Unable to load problematic albums\./);
  assert.match(elements.detail.innerHTML, /Problematic Files unavailable/);
  assert.doesNotMatch(elements.list.innerHTML, /Loading more results/);
});

test('a list with no rows and a page still to come asks for it and says Loading more results', () => {
  const { elements, seen } = renderPagedProblematicList({ problematicHasMore: true, problematicFiles: [] }, { rows: 0 });
  assert.deepEqual(seen.pageRequests, ['albums', 'artists']);
  assert.match(elements.list.innerHTML, /Loading more results…/);
});
