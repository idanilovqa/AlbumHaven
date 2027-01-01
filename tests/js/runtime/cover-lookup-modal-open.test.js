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
  'cover-lookup-modal-and-drawer.js',
);
const helperSource = fs.readFileSync(helperPath, 'utf8');

test('opening collection Cover Lookup does not start album gallery or task work', async () => {
  class TestButton {
    constructor() { this.hidden = false; this.disabled = false; }
  }
  const overlay = { hidden: true, classList: { toggle() {} } };
  const saveButton = new TestButton();
  const context = {
    window: {},
    state: {
      ui: { customCollectionArtworkByName: { Night: { image_url: '/night.jpg', filename: 'night.jpg' } } },
      coverLookup: { tasks: [], modal: { pastedImages: [] } },
    },
    HTMLButtonElement: TestButton,
    URLSearchParams,
    console,
    document: {
      body: { classList: { add() {} } },
      getElementById: id => ({
        'cover-lookup-modal': overlay,
        'cover-lookup-save-remote-button': saveButton,
      }[id] || null),
    },
  };
  vm.createContext(context);
  vm.runInContext(helperSource, context, { filename: helperPath });
  let galleryLoads = 0;
  let pollingStarts = 0;
  context.renderCoverLookupModal = () => {};
  context.refreshCoverLookupGallery = async () => { galleryLoads += 1; };
  context.ensureCoverLookupPolling = () => { pollingStarts += 1; };

  await context.openCustomCollectionCoverLookup('Night');

  assert.equal(overlay.hidden, false);
  assert.equal(context.state.coverLookup.modal.collectionName, 'Night');
  assert.equal(JSON.stringify(context.state.coverLookup.modal.localCovers), JSON.stringify([
    { image_url: '/night.jpg', filename: 'night.jpg' },
  ]));
  assert.equal(galleryLoads, 0);
  assert.equal(pollingStarts, 0);
  assert.equal(saveButton.hidden, false);
});

test('collection Cover Lookup renders one unlabeled local gallery and only the shared extractor', () => {
  const body = { innerHTML: '', scrollTop: 0 };
  const overlayClasses = new Set();
  const elements = {
    'cover-lookup-modal': { classList: { toggle: (name, on) => (on ? overlayClasses.add(name) : overlayClasses.delete(name)) } },
    'cover-lookup-modal-body': body,
    'cover-lookup-modal-subtitle': { innerHTML: '' },
    'cover-lookup-modal-status': { textContent: '', innerHTML: '' },
    'cover-lookup-find-better-button': { hidden: false, disabled: false },
    'cover-lookup-save-remote-button': { hidden: false, disabled: false },
  };
  const context = {
    window: {},
    URLSearchParams,
    escapeHtml: value => String(value || ''),
    ButtonComponent: { renderButton: ({ label, attributes = {} }) => `<button ${Object.entries(attributes).map(([key, value]) => `${key}="${value}"`).join(' ')}>${label}</button>` },
    state: {
      coverLookup: {
        tasks: [],
        modal: {
          collectionName: 'Night',
          localCovers: [{ image_url: '/night.jpg', filename: 'night.jpg' }],
          pastedImages: [],
          manualImageAttachments: [],
          manualUrlText: '',
        },
      },
    },
    document: { activeElement: null, getElementById: id => elements[id] || null },
  };
  vm.createContext(context);
  vm.runInContext(helperSource, context, { filename: helperPath });
  context.scheduleDeferredCoverLookupPreviews = () => {};

  context.renderCoverLookupModal();

  // Owner 2026-11-17: "Женя машинаCustom collection" ran together; a bold dot separates name and kind.
  assert.match(elements['cover-lookup-modal-subtitle'].innerHTML,
    /<span>Night<\/span><span class="cover-lookup-modal-subtitle-separator" aria-hidden="true"> • <\/span><span class="cover-lookup-modal-subtitle-meta">Custom collection<\/span>/);
  const css = fs.readFileSync(path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'css', 'runtime', 'cover-lookup-modal.css'), 'utf8');
  // Owner 2026-11-17: "do some spaces between the words and dot too" - the flex row drops the dot's spaces.
  assert.match(css, /\.cover-lookup-modal-subtitle-separator \{\s*white-space: pre;\s*font-weight: 700;/);
  assert.equal((body.innerHTML.match(/cover-lookup-gallery/g) || []).length, 1);
  assert.match(body.innerHTML, /data-cover-lookup-file-input/);
  assert.match(body.innerHTML, /data-add-cover-lookup-remote/);
  assert.doesNotMatch(body.innerHTML, /LOCAL|MANUAL SEARCH|Google|Yandex|POSSIBLE MATCHES|REMOTE/);
  assert.equal(elements['cover-lookup-find-better-button'].hidden, true);
  // Owner 2026-11-16: collection wording and a dialog sized to its few parts.
  assert.match(body.innerHTML, /placeholder="Paste an image or a direct image URL here"/);
  assert.equal(overlayClasses.has('is-custom-collection'), true);
  assert.match(css, /\.is-custom-collection > \.cover-lookup-modal-dialog \{[^}]*height: auto;/);
  assert.match(css, /\.is-custom-collection \.cover-lookup-modal-body \{ align-content: start; \}/);
  assert.match(css, /\.is-custom-collection \.cover-lookup-manual-open \{ margin-top: auto; \}/);
});

test('collection Cover Lookup saves the selected staged image without album mutation work', async () => {
  const requests = [];
  const artwork = { image_url: '/api/custom-collections/artwork/image?revision=2', revision: 2 };
  const context = {
    window: {},
    URLSearchParams,
    console,
    state: {
      ui: { customCollectionArtworkByName: {} },
      coverLookup: {
        modal: {
          collectionName: 'Night',
          pendingPastedImageId: 'chosen',
          pastedImages: [{ id: 'chosen', data_url: 'data:image/png;base64,AA==', filename: 'night.png' }],
          orderedCoverSelections: [],
        },
      },
    },
    fetch: async (url, options) => {
      requests.push({ url, body: JSON.parse(options.body) });
      return { ok: true, json: async () => ({ ok: true, artwork }) };
    },
    document: { getElementById: () => null },
  };
  vm.createContext(context);
  vm.runInContext(helperSource, context, { filename: helperPath });
  let closed = 0;
  let rendered = 0;
  context.closeCoverLookupModal = () => { closed += 1; };
  context.renderCurrentCustomCollectionArtwork = name => { assert.equal(name, 'Night'); rendered += 1; };

  await context.saveCoverFromLookup();

  assert.deepEqual(requests, [{
    url: '/api/custom-collections/artwork',
    body: {
      collection_name: 'Night',
      data_url: 'data:image/png;base64,AA==',
      filename: 'night.png',
    },
  }]);
  assert.equal(context.state.ui.customCollectionArtworkByName.Night.revision, 2);
  assert.equal(rendered, 1);
  assert.equal(closed, 1);
});

test('collection Cover Lookup deletes only its artwork row and keeps the editor open', async () => {
  const requests = [];
  const context = {
    window: {}, URLSearchParams, console,
    state: {
      ui: { customCollectionArtworkByName: { Night: { image_url: '/night.jpg' } } },
      coverLookup: { modal: { collectionName: 'Night', localCovers: [{ image_url: '/night.jpg' }] } },
    },
    fetch: async (url, options) => {
      requests.push({ url, method: options.method, body: JSON.parse(options.body) });
      return { ok: true, json: async () => ({ ok: true, deleted: true }) };
    },
    document: { getElementById: () => null },
  };
  vm.createContext(context);
  vm.runInContext(helperSource, context, { filename: helperPath });
  let detailRenders = 0;
  let modalRenders = 0;
  context.renderCurrentCustomCollectionArtwork = () => { detailRenders += 1; };
  context.renderCoverLookupModal = () => { modalRenders += 1; };

  await context.deleteCustomCollectionArtwork();

  assert.deepEqual(requests, [{
    url: '/api/custom-collections/artwork',
    method: 'DELETE',
    body: { collection_name: 'Night' },
  }]);
  assert.equal(context.state.ui.customCollectionArtworkByName.Night, null);
  assert.equal(context.state.coverLookup.modal.localCovers.length, 0);
  assert.equal(detailRenders, 1);
  assert.equal(modalRenders, 1);
});

test('collection Cover Lookup extracts linked images without creating a lookup task', async () => {
  const requests = [];
  const candidate = { id: 'linked', url: 'https://images.example/night.jpg', source: 'manual' };
  const input = { value: 'https://example.test/album' };
  const context = {
    window: {}, URLSearchParams, console,
    state: {
      coverLookup: {
        tasks: [],
        modal: {
          collectionName: 'Night', manualUrlText: input.value, manualImageAttachments: [],
          manualPendingCount: 0, possibleMatches: [],
        },
      },
    },
    fetch: async (url, options) => {
      requests.push({ url, body: JSON.parse(options.body) });
      return { ok: true, json: async () => ({ ok: true, candidates: [candidate] }) };
    },
    document: { getElementById: id => (id === 'cover-lookup-pasted-urls' ? input : null) },
  };
  vm.createContext(context);
  vm.runInContext(helperSource, context, { filename: helperPath });
  context.collectManualCoverLookupUrls = () => ['https://example.test/album'];
  context.renderCoverLookupModal = () => {};

  await context.addRemoteCoverLinksFromLookup();

  assert.deepEqual(requests, [{
    url: '/api/custom-collections/artwork/extract',
    body: { collection_name: 'Night', urls: ['https://example.test/album'] },
  }]);
  assert.equal(context.state.coverLookup.modal.possibleMatches[0].id, 'linked');
  assert.equal(context.state.coverLookup.tasks.length, 0);
  assert.equal(input.value, '');
});

test('collection Cover Lookup saves its selected linked image through the bounded remote route', async () => {
  const requests = [];
  const artwork = { revision: 4, image_url: '/collection.jpg' };
  const context = {
    window: {}, URLSearchParams, console,
    state: {
      ui: { customCollectionArtworkByName: {} },
      coverLookup: { modal: {
        collectionName: 'Night', selectedRemoteId: 'linked', pendingPastedImageId: '',
        possibleMatches: [{ id: 'linked', url: 'https://images.example/night.jpg' }],
        orderedCoverSelections: [], pastedImages: [],
      } },
    },
    fetch: async (url, options) => {
      requests.push({ url, body: JSON.parse(options.body) });
      return { ok: true, json: async () => ({ ok: true, artwork }) };
    },
    document: { getElementById: () => null },
  };
  vm.createContext(context);
  vm.runInContext(helperSource, context, { filename: helperPath });
  context.renderCurrentCustomCollectionArtwork = () => {};
  context.closeCoverLookupModal = () => {};

  await context.saveCoverFromLookup();

  assert.deepEqual(requests, [{
    url: '/api/custom-collections/artwork/remote',
    body: { collection_name: 'Night', url: 'https://images.example/night.jpg' },
  }]);
  assert.equal(context.state.ui.customCollectionArtworkByName.Night.revision, 4);
});

test('collection Cover Lookup selects a linked candidate without album selection state', () => {
  const context = {
    window: {}, URLSearchParams, console,
    state: { coverLookup: { modal: {
      collectionName: 'Night', possibleMatches: [{ id: 'linked', url: 'https://images.example/night.jpg' }],
      pendingPastedImageId: 'old', pendingLocalPath: '', selectedRemoteId: '',
      orderedCoverSelections: [],
    } } },
    document: { getElementById: () => null },
  };
  vm.createContext(context);
  vm.runInContext(helperSource, context, { filename: helperPath });
  context.renderCoverLookupModal = () => {};

  context.selectRemoteCoverFromLookup('linked');

  assert.equal(context.state.coverLookup.modal.selectedRemoteId, 'linked');
  assert.equal(context.state.coverLookup.modal.pendingPastedImageId, '');
  assert.equal(context.state.coverLookup.modal.orderedCoverSelections.length, 0);
});

test('pasted cover is painted into the hidden modal before it can reopen', () => {
  const saveStart = helperSource.indexOf('async function savePastedCoverFromLookup');
  const saveEnd = helperSource.indexOf('\nasync function ', saveStart + 1);
  const saveSource = helperSource.slice(saveStart, saveEnd < 0 ? undefined : saveEnd);
  const cacheIndex = saveSource.indexOf('cacheOptimisticLocalCoverGallery(album');
  const paintIndex = saveSource.indexOf('applyCoverLookupGalleryPayload(optimisticGallery');
  const closeIndex = saveSource.indexOf('closeCoverLookupModal()');

  assert.ok(cacheIndex >= 0);
  assert.ok(paintIndex > cacheIndex, 'optimistic LOCAL inventory must be painted after it is cached');
  assert.ok(closeIndex > paintIndex, 'the modal must retain the new pixels before it is hidden');
});
const tagEditHelperSource = fs.readFileSync(path.join(
  __dirname,
  '..',
  '..',
  '..',
  'music_app',
  'static',
  'js',
  'runtime',
  'utility-loaders-and-cover-lookup.js',
), 'utf8');
const ButtonComponent = require(path.join(__dirname, '../../../music_app/static/js/button-component.js'));

test('opening Cover Lookup starts one gallery request without loading notification history', async () => {
  class TestButton {
    setAttribute(name, value) { this[name] = String(value); }
    constructor() {
      this.hidden = false;
      this.disabled = false;
    }
  }
  const album = {
    album_artist: 'Neal Morse',
    name: 'Sola Scriptura',
    year: 2007,
  };
  const overlay = { hidden: true };
  const saveButton = new TestButton();
  let galleryRequestCount = 0;
  const context = {
    ButtonComponent,
    window: {},
    state: {
      coverLookup: {
        tasks: [],
        tasksSnapshot: '',
        appliedTaskUpdateSignatures: {},
        modal: { pastedImages: [] },
      },
    },
    HTMLButtonElement: TestButton,
    URLSearchParams,
    console,
    mergeCoverLookupTasksWithNotifications: (tasks) => tasks,
    showToast: () => {},
    fetch: async (url) => {
      if (url === '/utilities/cover-lookup/gallery') {
        galleryRequestCount += 1;
        return {
          ok: true,
          json: async () => ({ ok: true }),
        };
      }
      throw new Error(`Unexpected request: ${url}`);
    },
    document: {
      body: {
        classList: { add: () => {} },
      },
      getElementById: (id) => ({
        'cover-lookup-modal': overlay,
        'cover-lookup-save-remote-button': saveButton,
      }[id] || null),
    },
  };
  vm.createContext(context);
  vm.runInContext(helperSource, context, { filename: helperPath });
  context.renderCoverLookupModal = () => {};
  context.renderCoverLookupDrawer = () => {};
  context.ensureCoverLookupPolling = () => {};
  context.stopCoverLookupPollingIfIdle = () => {};
  context.applyCoverLookupTaskUpdates = () => {};
  context.applyCoverLookupGalleryPayload = () => {};
  context.markCoverLookupAutomaticImprovementSeen = async () => {};

  const openPromise = context.openCoverLookupModal(album, { taskId: 'sola-scriptura-lookup' });

  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(galleryRequestCount, 1);

  await openPromise;

  assert.equal(galleryRequestCount, 1);
});

test('opening a compact album does not inherit an unrelated compact lookup task', async () => {
  class TestButton {}
  const overlay = { hidden: true, classList: { toggle: () => {} } };
  const context = {
    window: {},
    state: {
      coverLookup: {
        tasks: [{ id: 'unrelated-task', album_payload: { album_id: 99, name: 'Other' } }],
        modal: { pastedImages: [] },
      },
    },
    HTMLButtonElement: TestButton,
    URLSearchParams,
    console,
    buildTrackPathSignature: () => '',
    sanitizeCoverLookupPossibleMatches: () => [],
    document: {
      body: { classList: { add: () => {} } },
      getElementById: id => (id === 'cover-lookup-modal' ? overlay : null),
    },
  };
  vm.createContext(context);
  vm.runInContext(helperSource, context, { filename: helperPath });
  context.renderCoverLookupModal = () => {};
  context.refreshCoverLookupGallery = async () => {};
  context.ensureCoverLookupPolling = () => {};

  await context.openCoverLookupModal({ album_id: 41, name: 'Current Release' });

  assert.equal(context.state.coverLookup.modal.taskId, '');
});

test('an optimistic album split sends its existing notification straight to the release chooser', async () => {
  class TestButton {}
  const firstPath = 'N:/Music/Artist/Album/01.flac';
  const secondPath = 'N:/Music/Artist/Album/02.flac';
  const oldAlbum = { album_id: 40, tracks: [{ path: firstPath }, { path: secondPath }] };
  const releases = [
    { key: 'artist::first release', name: 'First Release', tracks: [{ path: firstPath }] },
    { key: 'artist::second release', name: 'Second Release', tracks: [{ path: secondPath }] },
  ];
  const overlay = { hidden: true, classList: { toggle() {} } };
  const context = {
    window: {},
    state: {
      coverLookup: {
        tasks: [{ id: 'split-task', album_payload: oldAlbum }],
        modal: { pastedImages: [] },
      },
    },
    HTMLButtonElement: TestButton,
    URLSearchParams,
    console,
    getAlbumTrackPaths: album => new Set((album?.tracks || []).map(track => track.path)),
    document: {
      body: { classList: { add() {} } },
      getElementById: id => (id === 'cover-lookup-modal' ? overlay : null),
    },
  };
  vm.createContext(context);
  vm.runInContext(helperSource, context, { filename: helperPath });
  const choices = [];
  context.presentCoverLookupSplitChoice = async (current, options) => {
    choices.push({ current, options });
  };

  const optimisticSplit = context.recordCoverLookupOptimisticSplit(oldAlbum, releases);
  await context.openCoverLookupModal(oldAlbum, { taskId: 'split-task' });

  assert.equal(overlay.hidden, true, 'Cover Look Up never opens in front of the chooser');
  assert.deepEqual(
    JSON.parse(JSON.stringify(choices.map(choice => ({
      albumKeys: choice.current.map(album => album.key),
      trackCounts: choice.current.map(album => album.track_count),
      taskId: choice.options.taskId,
    })))),
    [{
      albumKeys: ['artist::first release', 'artist::second release'],
      trackCounts: [1, 1],
      taskId: 'split-task',
    }],
  );

  context.clearCoverLookupOptimisticSplit(optimisticSplit);
  context.renderCoverLookupModal = () => {};
  context.refreshCoverLookupGallery = async () => {};
  context.ensureCoverLookupPolling = () => {};
  await context.openCoverLookupModal(oldAlbum, { taskId: 'split-task' });

  assert.equal(choices.length, 1, 'a rolled-back split must not leave a stale chooser');
  assert.equal(overlay.hidden, false);
});

test('an optimistic split late-binds a notification that hydrates after the tag edit', async () => {
  class TestButton {}
  const firstPath = 'N:/Music/DDT/Remixes/01.flac';
  const secondPath = 'N:/Music/DDT/Remixes/02.flac';
  const original = {
    key: 'ddt::remixes',
    name: 'Remixes',
    tracks: [{ path: firstPath }, { path: secondPath }],
  };
  const releases = [
    { key: 'ddt::remixes', name: 'Remixes', tracks: [{ path: firstPath }] },
    { key: 'ddt::remixes 2', name: 'Remixes 2', tracks: [{ path: secondPath }] },
  ];
  const overlay = { hidden: true, classList: { toggle() {} } };
  const context = {
    window: {},
    state: { coverLookup: { tasks: [], modal: { pastedImages: [] } } },
    HTMLButtonElement: TestButton,
    URLSearchParams,
    console,
    getAlbumTrackPaths: album => new Set((album?.tracks || []).map(track => track.path)),
    mergeCoverLookupTasksWithNotifications: tasks => tasks,
    document: {
      body: { classList: { add() {} } },
      getElementById: id => (id === 'cover-lookup-modal' ? overlay : null),
    },
  };
  vm.createContext(context);
  vm.runInContext(helperSource, context, { filename: helperPath });
  const choices = [];
  context.presentCoverLookupSplitChoice = async current => choices.push(current);
  context.renderCoverLookupModal = () => {};
  context.refreshCoverLookupGallery = async () => {};
  context.ensureCoverLookupPolling = () => {};

  context.recordCoverLookupOptimisticSplit(original, releases);
  context.state.coverLookup.tasks = context.mergeCoverLookupTaskSummaries([{
    id: 'remixes-task',
    album: original.name,
    album_payload: { key: original.key, name: original.name },
  }], 'replace');
  await context.openCoverLookupModal(original, { taskId: 'remixes-task' });

  assert.equal(choices.length, 1);
  assert.deepEqual(Array.from(choices[0], release => release.name), ['Remixes', 'Remixes 2']);
});

test('a failed tag edit removes an unhydrated optimistic split before the notification loads', async () => {
  class TestButton {}
  const firstPath = 'N:/Music/DDT/Remixes/01.flac';
  const secondPath = 'N:/Music/DDT/Remixes/02.flac';
  const original = {
    key: 'ddt::remixes',
    name: 'Remixes',
    tracks: [{ path: firstPath }, { path: secondPath }],
  };
  const releases = [
    { key: 'ddt::remixes', name: 'Remixes', tracks: [{ path: firstPath }] },
    { key: 'ddt::remixes 2', name: 'Remixes 2', tracks: [{ path: secondPath }] },
  ];
  const overlay = { hidden: true, classList: { toggle() {} } };
  const context = {
    window: {},
    state: { coverLookup: { tasks: [], modal: { pastedImages: [] } } },
    HTMLButtonElement: TestButton,
    URLSearchParams,
    console,
    getAlbumTrackPaths: album => new Set((album?.tracks || []).map(track => track.path)),
    mergeCoverLookupTasksWithNotifications: tasks => tasks,
    document: {
      body: { classList: { add() {} } },
      getElementById: id => (id === 'cover-lookup-modal' ? overlay : null),
    },
  };
  vm.createContext(context);
  vm.runInContext(helperSource, context, { filename: helperPath });
  const choices = [];
  context.presentCoverLookupSplitChoice = async current => choices.push(current);
  context.renderCoverLookupModal = () => {};
  context.refreshCoverLookupGallery = async () => {};
  context.ensureCoverLookupPolling = () => {};

  const optimisticSplit = context.recordCoverLookupOptimisticSplit(original, releases);
  context.state.coverLookup.tasks = context.mergeCoverLookupTaskSummaries([{
    id: 'remixes-task', album: original.name, album_payload: original,
  }], 'replace');
  context.clearCoverLookupOptimisticSplit(optimisticSplit);
  await context.openCoverLookupModal(original, { taskId: 'remixes-task' });

  assert.equal(choices.length, 0);
  assert.equal(overlay.hidden, false);
});

test('a later optimistic rename updates the matching release before notification hydration', async () => {
  class TestButton {}
  const firstPath = 'N:/Music/DDT/Remixes/01.flac';
  const secondPath = 'N:/Music/DDT/Remixes/02.flac';
  const original = {
    key: 'ddt::remixes',
    name: 'Remixes',
    tracks: [{ path: firstPath }, { path: secondPath }],
  };
  const releases = [
    { key: 'ddt::remixes', name: 'Remixes', tracks: [{ path: firstPath }] },
    { key: 'ddt::remixes 2', name: 'Remixes 2', tracks: [{ path: secondPath }] },
  ];
  const renamedFirst = {
    key: 'ddt::remixes renamed',
    name: 'Remixes Renamed',
    tracks: [{ path: firstPath }],
  };
  const overlay = { hidden: true, classList: { toggle() {} } };
  const context = {
    window: {},
    state: { coverLookup: { tasks: [], modal: { pastedImages: [] } } },
    HTMLButtonElement: TestButton,
    URLSearchParams,
    console,
    getAlbumTrackPaths: album => new Set((album?.tracks || []).map(track => track.path)),
    mergeCoverLookupTasksWithNotifications: tasks => tasks,
    document: {
      body: { classList: { add() {} } },
      getElementById: id => (id === 'cover-lookup-modal' ? overlay : null),
    },
  };
  vm.createContext(context);
  vm.runInContext(helperSource, context, { filename: helperPath });
  const choices = [];
  context.presentCoverLookupSplitChoice = async current => choices.push(current);
  context.renderCoverLookupModal = () => {};
  context.refreshCoverLookupGallery = async () => {};
  context.ensureCoverLookupPolling = () => {};

  context.recordCoverLookupOptimisticSplit(original, releases);
  context.recordCoverLookupOptimisticSplit(releases[0], [renamedFirst]);
  context.state.coverLookup.tasks = context.mergeCoverLookupTaskSummaries([{
    id: 'remixes-task',
    album: original.name,
    album_payload: original,
  }], 'replace');
  await context.openCoverLookupModal(original, { taskId: 'remixes-task' });

  assert.equal(choices.length, 1);
  assert.deepEqual(
    Array.from(choices[0], release => release.name),
    ['Remixes Renamed', 'Remixes 2'],
  );
});

test('a later optimistic rename updates a matching release hydrated before the rename', async () => {
  class TestButton {}
  const firstPath = 'N:/Music/DDT/Remixes/01.flac';
  const secondPath = 'N:/Music/DDT/Remixes/02.flac';
  const original = { key: 'ddt::remixes', name: 'Remixes', tracks: [{ path: firstPath }, { path: secondPath }] };
  const releases = [
    { key: 'ddt::remixes', name: 'Remixes', tracks: [{ path: firstPath }] },
    { key: 'ddt::remixes 2', name: 'Remixes 2', tracks: [{ path: secondPath }] },
  ];
  const renamedFirst = { key: 'ddt::remixes renamed', name: 'Remixes Renamed', tracks: [{ path: firstPath }] };
  const overlay = { hidden: true, classList: { toggle() {} } };
  const context = {
    window: {},
    state: { coverLookup: { tasks: [{ id: 'remixes-task', album: original.name, album_payload: original }], modal: { pastedImages: [] } } },
    HTMLButtonElement: TestButton,
    URLSearchParams,
    console,
    getAlbumTrackPaths: album => new Set((album?.tracks || []).map(track => track.path)),
    document: {
      body: { classList: { add() {} } },
      getElementById: id => (id === 'cover-lookup-modal' ? overlay : null),
    },
  };
  vm.createContext(context);
  vm.runInContext(helperSource, context, { filename: helperPath });
  const choices = [];
  context.presentCoverLookupSplitChoice = async current => choices.push(current);
  context.renderCoverLookupDrawer = () => {};
  context.persistCoverLookupNotificationTasks = () => {};
  context.renderCoverLookupModal = () => {};
  context.refreshCoverLookupGallery = async () => {};
  context.ensureCoverLookupPolling = () => {};

  context.recordCoverLookupOptimisticSplit(original, releases);
  context.recordCoverLookupOptimisticSplit(releases[0], [renamedFirst]);
  await context.openCoverLookupModal(original, { taskId: 'remixes-task' });

  assert.deepEqual(
    Array.from(choices[0], release => release.name),
    ['Remixes Renamed', 'Remixes 2'],
  );
});

test('rolling back a chosen optimistic split rename keeps the final choice on its prior release', async () => {
  class TestButton {}
  const firstPath = 'N:/Music/DDT/Remixes/01.flac';
  const secondPath = 'N:/Music/DDT/Remixes/02.flac';
  const original = { key: 'ddt::remixes', name: 'Remixes', tracks: [{ path: firstPath }, { path: secondPath }] };
  const releases = [
    { key: 'ddt::remixes', name: 'Remixes', tracks: [{ path: firstPath }] },
    { key: 'ddt::remixes 2', name: 'Remixes 2', tracks: [{ path: secondPath }] },
  ];
  const renamedFirst = { key: 'ddt::renamed', name: 'Renamed', tracks: [{ path: firstPath }] };
  const overlay = { hidden: true, classList: { toggle() {} } };
  let choiceDialogCount = 0;
  const context = {
    window: { NavigationTree: { renderItem: () => '', setItemSelected() {} } },
    state: { coverLookup: { tasks: [], modal: { pastedImages: [] } } },
    HTMLButtonElement: TestButton,
    URLSearchParams,
    console,
    getAlbumTrackPaths: album => new Set((album?.tracks || []).map(track => track.path)),
    mergeCoverLookupTasksWithNotifications: tasks => tasks,
    buildUtilityAlbumArtbox: () => '',
    escapeHtml: value => String(value || ''),
    showAppFormDialog: async () => {
      choiceDialogCount += 1;
      return renamedFirst.key;
    },
    document: {
      body: { classList: { add() {} } },
      getElementById: id => (id === 'cover-lookup-modal' ? overlay : null),
    },
  };
  vm.createContext(context);
  vm.runInContext(helperSource, context, { filename: helperPath });
  context.renderCoverLookupModal = () => {};
  context.refreshCoverLookupGallery = async () => {};
  context.ensureCoverLookupPolling = () => {};

  context.recordCoverLookupOptimisticSplit(original, releases);
  const rename = context.recordCoverLookupOptimisticSplit(releases[0], [renamedFirst]);
  context.state.coverLookup.tasks = context.mergeCoverLookupTaskSummaries([{
    id: 'remixes-task', album: original.name, album_payload: original,
  }], 'replace');
  await context.openCoverLookupModal(original, { taskId: 'remixes-task' });
  assert.equal(context.state.coverLookup.modal.album.key, renamedFirst.key);

  context.clearCoverLookupOptimisticSplit(rename);
  await context.openCoverLookupModal(original, { taskId: 'remixes-task' });

  assert.equal(choiceDialogCount, 1, 'rollback must not ask again after the owner made a final choice');
  assert.equal(context.state.coverLookup.modal.album.key, releases[0].key);
  assert.equal(context.state.coverLookup.modal.album.identity_resolution, 'album_split_choice');
});

test('an optimistic re-merge replaces an unhydrated split before the notification loads', async () => {
  class TestButton {}
  const firstPath = 'N:/Music/DDT/Remixes/01.flac';
  const secondPath = 'N:/Music/DDT/Remixes/02.flac';
  const original = {
    key: 'ddt::remixes',
    name: 'Remixes',
    tracks: [{ path: firstPath }, { path: secondPath }],
  };
  const releases = [
    { key: 'ddt::remixes', name: 'Remixes', tracks: [{ path: firstPath }] },
    { key: 'ddt::remixes 2', name: 'Remixes 2', tracks: [{ path: secondPath }] },
  ];
  const merged = { ...original, tracks: [...original.tracks] };
  const overlay = { hidden: true, classList: { toggle() {} } };
  const context = {
    window: {},
    state: { coverLookup: { tasks: [], modal: { pastedImages: [] } } },
    HTMLButtonElement: TestButton,
    URLSearchParams,
    console,
    getAlbumTrackPaths: album => new Set((album?.tracks || []).map(track => track.path)),
    mergeCoverLookupTasksWithNotifications: tasks => tasks,
    document: {
      body: { classList: { add() {} } },
      getElementById: id => (id === 'cover-lookup-modal' ? overlay : null),
    },
  };
  vm.createContext(context);
  vm.runInContext(helperSource, context, { filename: helperPath });
  const choices = [];
  context.presentCoverLookupSplitChoice = async current => choices.push(current);
  context.renderCoverLookupModal = () => {};
  context.refreshCoverLookupGallery = async () => {};
  context.ensureCoverLookupPolling = () => {};

  context.recordCoverLookupOptimisticSplit(original, releases);
  const optimisticMerge = context.recordCoverLookupOptimisticSplit(releases[1], [merged]);
  context.state.coverLookup.tasks = context.mergeCoverLookupTaskSummaries([{
    id: 'remixes-task', album: original.name, album_payload: original,
  }], 'replace');
  await context.openCoverLookupModal(
    context.state.coverLookup.tasks[0].album_payload,
    { taskId: 'remixes-task' },
  );

  assert.equal(choices.length, 0);
  assert.equal(context.state.coverLookup.modal.album.key, merged.key);
  assert.deepEqual(
    Array.from(context.state.coverLookup.modal.album.tracks, track => track.path).sort(),
    [firstPath, secondPath],
  );

  context.clearCoverLookupOptimisticSplit(optimisticMerge);
  assert.equal(context.state.coverLookup.tasks[0].album_payload.key, original.key);
  await context.openCoverLookupModal(
    context.state.coverLookup.tasks[0].album_payload,
    { taskId: 'remixes-task' },
  );
  assert.equal(choices.length, 1, 'rollback restores the late-hydrated split chooser');
});

test('an optimistic re-merge replaces a split notification with the current merged album', async () => {
  class TestButton {}
  const firstPath = 'N:/Music/Artist/Album/01.flac';
  const secondPath = 'N:/Music/Artist/Album/02.flac';
  const oldAlbum = { album_id: 40, tracks: [{ path: firstPath }, { path: secondPath }] };
  const releases = [
    { key: 'artist::first release', name: 'First Release', tracks: [{ path: firstPath }] },
    { key: 'artist::second release', name: 'Second Release', tracks: [{ path: secondPath }] },
  ];
  const mergedAlbum = {
    key: 'artist::merged release',
    name: 'Merged Release',
    tracks: [{ path: firstPath }, { path: secondPath }],
  };
  const overlay = { hidden: true, classList: { toggle() {} } };
  const persisted = [];
  const context = {
    window: {},
    state: {
      coverLookup: {
        tasks: [{ id: 'split-task', album: 'Old Album', album_payload: oldAlbum }],
        modal: { pastedImages: [] },
      },
    },
    HTMLButtonElement: TestButton,
    URLSearchParams,
    console,
    getAlbumTrackPaths: album => new Set((album?.tracks || []).map(track => track.path)),
    persistCoverLookupNotificationTasks: tasks => persisted.push(tasks),
    document: {
      body: { classList: { add() {} } },
      getElementById: id => (id === 'cover-lookup-modal' ? overlay : null),
    },
  };
  vm.createContext(context);
  vm.runInContext(helperSource, context, { filename: helperPath });
  const choices = [];
  context.presentCoverLookupSplitChoice = async current => choices.push(current);
  context.renderCoverLookupDrawer = () => {};
  context.renderCoverLookupModal = () => {};
  context.refreshCoverLookupGallery = async () => {};
  context.ensureCoverLookupPolling = () => {};

  context.recordCoverLookupOptimisticSplit(oldAlbum, releases);
  const optimisticMerge = context.recordCoverLookupOptimisticSplit(releases[0], [mergedAlbum]);
  await context.openCoverLookupModal(
    context.state.coverLookup.tasks[0].album_payload,
    { taskId: 'split-task' },
  );

  assert.deepEqual(choices, [], 'the obsolete split chooser is removed immediately');
  assert.equal(context.state.coverLookup.modal.album.key, mergedAlbum.key);
  assert.equal(context.state.coverLookup.tasks[0].album, mergedAlbum.name);
  assert.equal(persisted.length, 1, 'the optimistic notification target is persisted');

  context.state.coverLookup.tasks[0] = {
    ...context.state.coverLookup.tasks[0],
    status: 'running',
    progress_label: 'Searching providers...',
  };
  context.clearCoverLookupOptimisticSplit(optimisticMerge);
  assert.equal(context.state.coverLookup.tasks[0].album_payload.album_id, oldAlbum.album_id);
  assert.equal(context.state.coverLookup.tasks[0].status, 'running', 'rollback keeps newer task progress');
  await context.openCoverLookupModal(oldAlbum, { taskId: 'split-task' });
  assert.equal(choices.length, 1, 'rollback restores the prior split chooser');
});

test('production optimistic split and re-merge keep notification and immediate track membership current', async () => {
  class TestButton {}
  const tracks = Array.from({ length: 4 }, (_value, index) => ({
    path: `N:/Music/DDT/Remixes/0${index + 1}.flac`,
    album: 'Remixes',
    album_artist: 'DDT',
    title: `Track ${index + 1}`,
    track_number: index + 1,
  }));
  const original = { key: 'ddt::remixes', name: 'Remixes', album_artist: 'DDT', tracks };
  const overlay = { hidden: true, classList: { toggle() {} } };
  const context = {
    window: {},
    state: {
      coverLookup: {
        tasks: [{ id: 'remixes-task', album: original.name, album_payload: original }],
        modal: { pastedImages: [] },
      },
    },
    HTMLButtonElement: TestButton,
    URLSearchParams,
    console,
    deepCloneJson: value => JSON.parse(JSON.stringify(value)),
    formatAlbumDuration: () => '',
    formatCanonicalAlbumDuration: () => '',
    findVisibleAlbumByTrackPaths: () => null,
    getAlbumTrackPaths: album => new Set((album?.tracks || []).map(track => track.path)),
    persistCoverLookupNotificationTasks() {},
    document: {
      body: { classList: { add() {} } },
      getElementById: id => (id === 'cover-lookup-modal' ? overlay : null),
    },
  };
  vm.createContext(context);
  vm.runInContext(tagEditHelperSource, context);
  vm.runInContext(helperSource, context, { filename: helperPath });
  const choices = [];
  context.presentCoverLookupSplitChoice = async releases => choices.push(releases);
  context.renderCoverLookupDrawer = () => {};
  context.renderCoverLookupModal = () => {};
  context.refreshCoverLookupGallery = async () => {};
  context.ensureCoverLookupPolling = () => {};

  const split = context.buildOptimisticUpdatedAlbumsFromEdits(original, {
    [tracks[0].path]: { album: 'Remixes 2' },
    [tracks[1].path]: { album: 'Remixes 2' },
  });
  context.recordCoverLookupOptimisticSplit(original, split);
  await context.openCoverLookupModal(original, { taskId: 'remixes-task' });
  assert.deepEqual(Array.from(choices[0], album => album.tracks.length), [2, 2]);

  const source = split.find(album => album.name === 'Remixes');
  const destination = split.find(album => album.name === 'Remixes 2');
  context.getIndexedAlbum = key => (key === source.key ? source : null);
  const merged = context.buildOptimisticUpdatedAlbumsFromEdits(destination, {
    [tracks[0].path]: { album: 'Remixes' },
    [tracks[1].path]: { album: 'Remixes' },
  });
  context.recordCoverLookupOptimisticSplit(destination, merged);
  await context.openCoverLookupModal(original, { taskId: 'remixes-task' });

  assert.equal(choices.length, 1, 'the merged notification must not reopen the obsolete split chooser');
  assert.equal(context.state.coverLookup.modal.album.name, 'Remixes');
  assert.deepEqual(
    Array.from(context.state.coverLookup.modal.album.tracks, track => track.path).sort(),
    tracks.map(track => track.path).sort(),
  );
});

// BUGFIX-05 case 2 (owner, regression 2026-12-11; FTC-TAGS-065): the split left a missing file's track in
// Ремиксы, and the library then dropped that track. Merging Ремиксы2 back makes one Ремиксы without it, so no
// album holds every track the split had; the merge still ends the split, and the notification opens Cover Look Up.
test('a merge back into a release that lost a missing track still ends the split', async () => {
  class TestButton {}
  const tracks = Array.from({ length: 5 }, (_value, index) => ({
    path: `N:/Music/DDT/Remixes/0${index + 1}.mp3`,
    album: 'Remixes',
    album_artist: 'DDT',
    year: 2000,
    title: `Track ${index + 1}`,
    track_number: index + 1,
  }));
  const original = { album_id: 101, key: 'ddt::remixes', name: 'Remixes', album_artist: 'DDT', year: 2000, tracks };
  const overlay = { hidden: true, classList: { toggle() {} } };
  const context = {
    window: {},
    state: {
      coverLookup: {
        tasks: [{ id: 'remixes-task', album: original.name, album_payload: original }],
        modal: { pastedImages: [] },
      },
    },
    HTMLButtonElement: TestButton,
    URLSearchParams,
    console,
    deepCloneJson: value => JSON.parse(JSON.stringify(value)),
    formatAlbumDuration: () => '',
    formatCanonicalAlbumDuration: () => '',
    findVisibleAlbumByTrackPaths: () => null,
    getAlbumTrackPaths: album => new Set((album?.tracks || []).map(track => track.path)),
    persistCoverLookupNotificationTasks() {},
    document: {
      body: { classList: { add() {} } },
      getElementById: id => (id === 'cover-lookup-modal' ? overlay : null),
    },
  };
  vm.createContext(context);
  vm.runInContext(tagEditHelperSource, context);
  vm.runInContext(helperSource, context, { filename: helperPath });
  const choices = [];
  context.presentCoverLookupSplitChoice = async releases => choices.push(releases);
  context.renderCoverLookupDrawer = () => {};
  context.renderCoverLookupModal = () => {};
  context.refreshCoverLookupGallery = async () => {};
  context.ensureCoverLookupPolling = () => {};

  // The split as saved: 04 and 05 moved; 03 (missing from disk) stayed in Remixes.
  const split = context.buildOptimisticUpdatedAlbumsFromEdits(original, {
    [tracks[3].path]: { album: 'Remixes 2' },
    [tracks[4].path]: { album: 'Remixes 2' },
  });
  context.recordCoverLookupOptimisticSplit(original, split);
  await context.openCoverLookupModal(original, { taskId: 'remixes-task' });
  assert.deepEqual(Array.from(choices[0], album => album.tracks.length), [3, 2]);

  // The library dropped 03, so the Gallery's Remixes holds 01 and 02 when Remixes 2 is merged back.
  const source = { ...split.find(album => album.name === 'Remixes'), tracks: tracks.slice(0, 2) };
  const destination = split.find(album => album.name === 'Remixes 2');
  context.getIndexedAlbum = key => (key === source.key ? source : null);
  const merged = context.buildOptimisticUpdatedAlbumsFromEdits(destination, {
    [tracks[3].path]: { album: 'Remixes' },
    [tracks[4].path]: { album: 'Remixes' },
  });
  context.recordCoverLookupOptimisticSplit(destination, merged);
  await context.openCoverLookupModal(original, { taskId: 'remixes-task' });

  assert.equal(choices.length, 1, 'the merged notification must not reopen the obsolete split chooser');
  assert.equal(context.state.coverLookup.modal.album.name, 'Remixes');
});

test('an explicitly chosen split release redirects to the survivor after re-merge and stale completion', async () => {
  class TestButton {}
  const tracks = Array.from({ length: 4 }, (_value, index) => ({
    path: `N:/Music/DDT/Remixes/0${index + 1}.flac`,
    album: 'Remixes',
    album_artist: 'DDT',
  }));
  const original = { key: 'ddt::remixes', name: 'Remixes', album_artist: 'DDT', tracks };
  const releases = [
    { key: 'ddt::remixes', name: 'Remixes', album_artist: 'DDT', tracks: tracks.slice(2), identity_resolution: 'album_split_choice' },
    { key: 'ddt::remixes 2', name: 'Remixes 2', album_artist: 'DDT', tracks: tracks.slice(0, 2), identity_resolution: 'album_split_choice' },
  ];
  const merged = { ...releases[1], key: original.key, name: original.name, tracks: [...tracks] };
  const overlay = { hidden: true, classList: { toggle() {} } };
  let choiceDialogCount = 0;
  const context = {
    window: { NavigationTree: { renderItem: () => '', setItemSelected() {} } },
    state: {
      coverLookup: {
        tasks: [{ id: 'remixes-task', status: 'running', album: original.name, album_payload: original }],
        modal: { pastedImages: [] },
      },
    },
    HTMLButtonElement: TestButton,
    URLSearchParams,
    console,
    getAlbumTrackPaths: album => new Set((album?.tracks || []).map(track => track.path)),
    mergeCoverLookupTasksWithNotifications: tasksToMerge => tasksToMerge,
    persistCoverLookupNotificationTasks() {},
    buildUtilityAlbumArtbox: () => '',
    showAppFormDialog: async () => {
      choiceDialogCount += 1;
      return releases[1].key;
    },
    document: {
      body: { classList: { add() {} } },
      getElementById: id => (id === 'cover-lookup-modal' ? overlay : null),
    },
  };
  vm.createContext(context);
  vm.runInContext(helperSource, context, { filename: helperPath });
  context.renderCoverLookupDrawer = () => {};
  context.renderCoverLookupModal = () => {};
  context.refreshCoverLookupGallery = async () => {};
  context.ensureCoverLookupPolling = () => {};

  context.recordCoverLookupOptimisticSplit(original, releases);
  await context.openCoverLookupModal(original, { taskId: 'remixes-task' });
  assert.equal(choiceDialogCount, 1);
  assert.equal(context.state.coverLookup.modal.album.key, releases[1].key);

  context.recordCoverLookupOptimisticSplit(releases[1], [merged]);
  context.state.coverLookup.tasks = context.mergeCoverLookupTaskSummaries([{
    id: 'remixes-task',
    status: 'completed',
    album: releases[1].name,
    album_payload: releases[1],
  }], 'refresh');
  await context.openCoverLookupModal(
    context.state.coverLookup.tasks[0].album_payload,
    { taskId: 'remixes-task' },
  );

  assert.equal(choiceDialogCount, 1, 'the obsolete split chooser must not return');
  assert.equal(context.state.coverLookup.modal.album.key, merged.key);
  assert.equal(context.state.coverLookup.modal.album.name, 'Remixes');
  assert.notEqual(context.state.coverLookup.modal.album.identity_resolution, 'album_split_choice');
  assert.deepEqual(
    Array.from(context.state.coverLookup.modal.album.tracks, track => track.path).sort(),
    tracks.map(track => track.path).sort(),
  );
});

test('stale task polling cannot regress an active optimistic split or re-merge', async () => {
  class TestButton {}
  const tracks = Array.from({ length: 4 }, (_value, index) => ({
    path: `N:/Music/DDT/Remixes/0${index + 1}.flac`,
  }));
  const original = { key: 'ddt::remixes', name: 'Remixes', album_artist: 'DDT', tracks };
  const releases = [
    { key: 'ddt::remixes', name: 'Remixes', album_artist: 'DDT', tracks: tracks.slice(2) },
    { key: 'ddt::remixes 2', name: 'Remixes 2', album_artist: 'DDT', tracks: tracks.slice(0, 2) },
  ];
  const merged = {
    ...original,
    cover_ref: 'N:/Music/DDT/Remixes/folder.jpg',
    tracks: [...tracks],
  };
  const overlay = { hidden: true, classList: { toggle() {} } };
  const context = {
    window: {},
    state: {
      coverLookup: {
        tasks: [{
          id: 'remixes-task', status: 'running', progress_label: 'Searching...',
          album: original.name, album_payload: original,
        }],
        modal: { pastedImages: [] },
      },
    },
    HTMLButtonElement: TestButton,
    URLSearchParams,
    console,
    getAlbumTrackPaths: album => new Set((album?.tracks || []).map(track => track.path)),
    mergeCoverLookupTasksWithNotifications: tasksToMerge => tasksToMerge,
    persistCoverLookupNotificationTasks() {},
    document: {
      body: { classList: { add() {} } },
      getElementById: id => (id === 'cover-lookup-modal' ? overlay : null),
    },
  };
  vm.createContext(context);
  vm.runInContext(helperSource, context, { filename: helperPath });
  const choices = [];
  context.presentCoverLookupSplitChoice = async current => choices.push(current);
  context.renderCoverLookupDrawer = () => {};
  context.renderCoverLookupModal = () => {};
  context.refreshCoverLookupGallery = async () => {};
  context.ensureCoverLookupPolling = () => {};

  context.recordCoverLookupOptimisticSplit(original, releases);
  context.state.coverLookup.tasks = context.mergeCoverLookupTaskSummaries([{
    id: 'remixes-task', status: 'pending', progress_label: 'Queued',
    album: original.name, album_payload: original,
  }], 'refresh');
  await context.openCoverLookupModal(original, { taskId: 'remixes-task' });
  assert.equal(choices.length, 1, 'the stale pre-split task still opens the optimistic chooser');
  assert.equal(context.state.coverLookup.tasks[0].status, 'running');
  assert.equal(context.state.coverLookup.tasks[0].progress_label, 'Searching...');

  context.recordCoverLookupOptimisticSplit(releases[1], [merged]);
  Object.assign(context.state.coverLookup.tasks[0], {
    current_user_cover_preview_url: '/cover?album=remixes&v=optimistic',
    current_cover_preview_url: '/cover?album=remixes&v=current',
    notification_action_taken: true,
    cancel_requested: true,
    result_kind: '',
    created_at: '2026-11-12T12:00:00Z',
    finished_at: '',
    notification_completed_at: '',
    possible_matches: [{ id: 'optimistic-candidate' }],
    possible_match_count: 1,
    candidate_updated_at: '2026-11-12T12:00:01Z',
    job_kind: 'optimistic-remerge',
    selected_candidate_id: 'optimistic-candidate',
    updated_albums: [merged],
  });
  assert.equal(
    context.state.coverLookup.tasks[0].album_payload.cover_ref,
    merged.cover_ref,
    'the optimistic re-merge updates the task payload before the next poll',
  );
  context.state.coverLookup.tasks = context.mergeCoverLookupTaskSummaries([{
    id: 'remixes-task', status: 'pending', progress_label: 'Queued',
    current_user_cover_preview_url: '', notification_action_taken: false,
    current_cover_preview_url: '/cover?album=remixes&v=stale',
    cancel_requested: false, result_kind: 'interrupted',
    created_at: '2026-11-12T11:00:00Z', finished_at: '2026-11-12T11:01:00Z',
    notification_completed_at: '2026-11-12T11:01:00Z',
    possible_matches: [{ id: 'stale-candidate' }], possible_match_count: 0,
    candidate_updated_at: '2026-11-12T11:00:01Z', job_kind: 'stale-search',
    selected_candidate_id: 'stale-candidate', updated_albums: [original],
    album: original.name, album_payload: original,
  }], 'refresh');
  await context.openCoverLookupModal(
    context.state.coverLookup.tasks[0].album_payload,
    { taskId: 'remixes-task' },
  );

  assert.equal(choices.length, 1, 'the stale poll must not restore the obsolete split chooser');
  assert.equal(context.state.coverLookup.modal.album.key, merged.key);
  assert.equal(context.state.coverLookup.modal.album.tracks.length, tracks.length);
  assert.equal(context.state.coverLookup.tasks[0].status, 'running');
  assert.equal(context.state.coverLookup.tasks[0].progress_label, 'Searching...');
  assert.equal(
    context.state.coverLookup.tasks[0].album_payload.cover_ref,
    merged.cover_ref,
    'the stale pending response must not discard optimistic re-merge metadata',
  );
  assert.equal(
    context.state.coverLookup.tasks[0].current_user_cover_preview_url,
    '/cover?album=remixes&v=optimistic',
  );
  assert.equal(
    context.state.coverLookup.tasks[0].current_cover_preview_url,
    '/cover?album=remixes&v=current',
  );
  assert.equal(context.state.coverLookup.tasks[0].notification_action_taken, true);
  assert.equal(context.state.coverLookup.tasks[0].cancel_requested, true);
  assert.equal(context.state.coverLookup.tasks[0].result_kind, '');
  assert.equal(context.state.coverLookup.tasks[0].created_at, '2026-11-12T12:00:00Z');
  assert.equal(context.state.coverLookup.tasks[0].finished_at, '');
  assert.equal(context.state.coverLookup.tasks[0].notification_completed_at, '');
  assert.deepEqual(
    Array.from(context.state.coverLookup.tasks[0].possible_matches, candidate => candidate.id),
    ['optimistic-candidate'],
  );
  assert.equal(context.state.coverLookup.tasks[0].possible_match_count, 1);
  assert.equal(context.state.coverLookup.tasks[0].candidate_updated_at, '2026-11-12T12:00:01Z');
  assert.equal(context.state.coverLookup.tasks[0].job_kind, 'optimistic-remerge');
  assert.equal(context.state.coverLookup.tasks[0].selected_candidate_id, 'optimistic-candidate');
  assert.equal(context.state.coverLookup.tasks[0].updated_albums[0].cover_ref, merged.cover_ref);

  context.state.coverLookup.tasks = [{
    id: 'reused-task',
    status: 'running',
    search_generation: 'generation-old',
    created_at: '2026-11-12T11:00:00Z',
    possible_matches: [{ id: 'old-candidate' }],
  }];
  context.state.coverLookup.tasks = context.mergeCoverLookupTaskSummaries([{
    id: 'reused-task',
    status: 'pending',
    search_generation: 'generation-new',
    created_at: '2026-11-12T12:00:00Z',
    possible_matches: [{ id: 'new-candidate' }],
  }], 'refresh');
  assert.equal(context.state.coverLookup.tasks[0].status, 'pending');
  assert.equal(context.state.coverLookup.tasks[0].search_generation, 'generation-new');
  assert.deepEqual(
    Array.from(context.state.coverLookup.tasks[0].possible_matches, candidate => candidate.id),
    ['new-candidate'],
    'a newer durable search generation may reuse the task id',
  );

  context.state.coverLookup.tasks = [{
    id: 'same-generation-task', status: 'running', search_generation: 'generation-same',
    possible_matches: [{ id: 'current-candidate' }],
  }];
  context.state.coverLookup.tasks = context.mergeCoverLookupTaskSummaries([{
    id: 'same-generation-task', status: 'pending', search_generation: 'generation-same',
    possible_matches: [{ id: 'stale-candidate' }],
  }], 'refresh');
  assert.equal(context.state.coverLookup.tasks[0].status, 'running');
  assert.equal(context.state.coverLookup.tasks[0].possible_matches[0].id, 'current-candidate');

  for (const [currentGeneration, incomingGeneration] of [
    ['generation-old', ''],
    ['', 'generation-new'],
  ]) {
    context.state.coverLookup.tasks = [{
      id: 'mixed-generation-task', status: 'running', search_generation: currentGeneration,
      created_at: '2026-11-12T11:00:00Z',
    }];
    context.state.coverLookup.tasks = context.mergeCoverLookupTaskSummaries([{
      id: 'mixed-generation-task', status: 'pending', search_generation: incomingGeneration,
      created_at: '2026-11-12T12:00:00Z',
    }], 'refresh');
    assert.equal(
      context.state.coverLookup.tasks[0].status,
      'pending',
      'mixed legacy/durable generations are not proven stale',
    );
  }

  vm.runInContext(`coverLookupPendingRemoteSaves.set('generation-save-task', {
    saveGeneration: 'old-save-generation'
  })`, context);
  context.state.coverLookup.tasks = [{
    id: 'generation-save-task', status: 'running', search_generation: 'generation-old',
    created_at: '2026-11-12T11:00:00Z',
  }];
  context.state.coverLookup.tasks = context.mergeCoverLookupTaskSummaries([{
    id: 'generation-save-task', status: 'pending', search_generation: 'generation-new',
    created_at: '2026-11-12T12:00:00Z',
  }], 'refresh');
  const appliedAlbums = [];
  context.state.coverLookup.appliedTaskUpdateSignatures = {};
  context.clearOptimisticAlbumCovers = albums => appliedAlbums.push(...albums);
  context.markAlbumCoverRefsFresh = () => {};
  context.syncCoverLookupAlbumReferences = () => {};
  context.refreshCoverLookupAlbumArtwork = () => {};
  const newGenerationTerminal = {
    id: 'generation-save-task',
    status: 'completed',
    search_generation: 'generation-new',
    save_generation: '',
    updated_albums: [merged],
  };
  context.applyCoverLookupTaskUpdates(newGenerationTerminal);
  assert.equal(
    appliedAlbums.length,
    1,
    'a reused task generation must not inherit the previous generation save marker',
  );

  vm.runInContext(`coverLookupPendingRemoteSaves.set('same-generation-save-task', {
    saveGeneration: 'active-save-generation'
  })`, context);
  context.state.coverLookup.tasks = [{
    id: 'same-generation-save-task', status: 'running', search_generation: 'generation-same',
  }];
  context.mergeCoverLookupTaskSummaries([{
    id: 'same-generation-save-task', status: 'pending', search_generation: 'generation-same',
  }], 'refresh');
  assert.equal(context.isStalePendingRemoteSaveUpdate({
    id: 'same-generation-save-task', status: 'completed', save_generation: 'older-save-generation',
  }), true, 'same-generation save suppression remains active');

  vm.runInContext(`coverLookupPendingRemoteSaves.set('older-generation-task', {
    saveGeneration: 'current-save-generation'
  })`, context);
  context.state.coverLookup.tasks = [{
    id: 'older-generation-task', status: 'running', search_generation: 'generation-current',
    created_at: '2026-11-12T12:00:00Z',
  }];
  context.state.coverLookup.tasks = context.mergeCoverLookupTaskSummaries([{
    id: 'older-generation-task', status: 'pending', search_generation: 'generation-older',
    created_at: '2026-11-12T11:00:00Z',
  }], 'refresh');
  assert.equal(context.state.coverLookup.tasks[0].search_generation, 'generation-current');
  assert.equal(context.isStalePendingRemoteSaveUpdate({
    id: 'older-generation-task', status: 'completed', save_generation: 'older-save-generation',
  }), true, 'an older generation cannot retire the current save marker');

  for (const [currentCreatedAt, incomingCreatedAt] of [
    ['2026-11-12T12:00:00Z', '2026-11-12T12:00:00Z'],
    ['', '2026-11-12T13:00:00Z'],
    ['2026-11-12T12:00:00Z', 'not-a-date'],
  ]) {
    context.state.coverLookup.tasks = [{
      id: 'unproven-generation-task', status: 'running', search_generation: 'generation-current',
      created_at: currentCreatedAt,
    }];
    context.state.coverLookup.tasks = context.mergeCoverLookupTaskSummaries([{
      id: 'unproven-generation-task', status: 'pending', search_generation: 'generation-other',
      created_at: incomingCreatedAt,
    }], 'refresh');
    assert.equal(
      context.state.coverLookup.tasks[0].search_generation,
      'generation-current',
      'equal or invalid execution timestamps cannot prove newer ownership',
    );
  }
});

test('split album conflict closes Cover Lookup, asks in a compact chooser, then opens the chosen release', async () => {
  class TestButton {}
  const oldAlbum = { album_id: 40, name: 'Old Album', album_artist: 'Artist' };
  const firstRelease = {
    album_id: 41,
    identity_resolution: 'album_split_choice',
    key: 'artist::first release',
    name: 'First Release',
    album_artist: 'Artist',
    year: 2001,
    track_count: 8,
  };
  const secondRelease = {
    album_id: 42,
    identity_resolution: 'album_split_choice',
    key: 'artist::second release',
    name: 'Second Release',
    album_artist: 'Artist',
    year: 2002,
    track_count: 6,
  };
  const requests = [];
  const toasts = [];
  const renders = [];
  const overlay = {
    hidden: false,
    classList: { contains: () => false, toggle: () => {} },
    querySelector: () => null,
  };
  const context = {
    window: {},
    state: {
      coverLookup: {
        tasks: [],
        modal: { album: oldAlbum, taskId: 'stale-task', pastedImages: [] },
      },
    },
    URLSearchParams,
    HTMLButtonElement: TestButton,
    console,
    buildTrackPathSignature: () => '',
    sanitizeCoverLookupPossibleMatches: () => [],
    showToast: (...args) => toasts.push(args),
    fetch: async (url, options) => {
      if (url === '/utilities/cover-lookup/pasted-images/list') return { ok: true, json: async () => ({ ok: true, items: [] }) };
      const request = JSON.parse(options.body);
      requests.push(request);
      if (requests.length === 1) {
        return {
          ok: false,
          json: async () => ({
            ok: false,
            error: 'This album was split—choose the current release',
            resolution_kind: 'album_split',
            current_releases: [firstRelease, secondRelease],
          }),
        };
      }
      return { ok: true, json: async () => ({ ok: true }) };
    },
    document: {
      body: { classList: { add: () => {} } },
      getElementById: id => (id === 'cover-lookup-modal' ? overlay : null),
    },
  };
  const dialogs = [];
  context.NavigationTree = {
    renderItem: (item) => `<button data-cover-lookup-split-release="${item.attributes['data-cover-lookup-split-release']}">${item.label}|${item.count}</button>`,
    setItemSelected: () => {},
  };
  context.window.NavigationTree = context.NavigationTree;
  context.buildUtilityAlbumArtbox = () => '<span class="album-artbox"></span>';
  context.closeCoverLookupModal = () => { overlay.hidden = true; };
  context.showAppFormDialog = async (options) => {
    dialogs.push({ options, overlayHidden: overlay.hidden });
    return '42';
  };
  vm.createContext(context);
  vm.runInContext(helperSource, context, { filename: helperPath });
  context.renderCoverLookupModal = () => { renders.push(context.state.coverLookup.modal.album?.album_id); };
  context.applyCoverLookupGalleryPayload = () => {};
  context.markCoverLookupAutomaticImprovementSeen = async () => {};
  context.ensureCoverLookupPolling = () => {};
  context.isCoverLookupMobileSheet = () => false;

  await context.refreshCoverLookupGallery();
  await new Promise((resolve) => setImmediate(resolve));

  assert.equal(dialogs.length, 1);
  assert.equal(dialogs[0].overlayHidden, true, 'Cover Look Up is not shown behind the split chooser');
  assert.equal(dialogs[0].options.title, 'Choose the current release');
  assert.match(dialogs[0].options.contentHtml, /First Release\|8 tracks[\s\S]*Second Release\|6 tracks/);
  assert.deepEqual(toasts, []);
  assert.equal(context.state.coverLookup.modal.album.album_id, 42);
  assert.equal(context.state.coverLookup.modal.taskId, 'stale-task');
  assert.deepEqual(
    requests.find((request) => request.album?.album_id === secondRelease.album_id),
    { album: secondRelease, task_id: 'stale-task' },
  );

  // UI-5 (owner, 11-08 evening): once the user has chosen a release, that's it. Reopening the notification or
  // a task update replacing the open album goes to the chosen release; the chooser never comes back.
  overlay.hidden = true;
  await context.openCoverLookupModal(oldAlbum, { taskId: 'stale-task' });
  assert.equal(dialogs.length, 1, 'no second chooser');
  assert.equal(context.state.coverLookup.modal.album.album_id, 42);
  assert.equal(requests.at(-1).album.identity_resolution, 'album_split_choice');
  context.state.coverLookup.modal.album = { ...firstRelease, identity_resolution: undefined };
  context.handleCoverLookupSplitResponse([firstRelease, secondRelease]);
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(dialogs.length, 1, 'a split answer for the chosen notification restores the choice instead of asking');
  assert.equal(context.state.coverLookup.modal.album.album_id, 42);
});

test('UI-5: a split answer is handled even when a newer gallery request has started during a search', async () => {
  const album = { album_id: 7, name: 'Ремиксы', key: 'ddt::remixes' };
  const releases = [{ album_id: 1, name: 'A', track_count: 3 }, { album_id: 2, name: 'B', track_count: 3 }];
  const overlay = { hidden: false, classList: { contains: () => false, toggle: () => {} }, querySelector: () => null };
  let release;
  const context = {
    window: {},
    state: { coverLookup: { tasks: [], modal: { album, taskId: 'running-task', pastedImages: [] } } },
    console,
    showToast: () => {},
    fetch: () => new Promise((resolve) => { release = resolve; }),
    document: { body: { classList: { add: () => {} } }, getElementById: (id) => (id === 'cover-lookup-modal' ? overlay : null) },
  };
  vm.createContext(context);
  vm.runInContext(helperSource, context, { filename: helperPath });
  const handled = [];
  context.handleCoverLookupSplitResponse = (current) => handled.push(current.length);
  context.renderCoverLookupModal = () => {};
  const first = context.refreshCoverLookupGallery(false);
  const firstResponse = release;
  void context.refreshCoverLookupGallery(false);
  firstResponse({ ok: false, json: async () => ({ ok: false, resolution_kind: 'album_split', current_releases: releases }) });
  await first;
  assert.deepEqual(handled, [2], 'the progress poll that superseded the request does not swallow the split');
});

test('notification Cover Lookup uses a sheet on mobile without presenting a mobile page', async () => {
  class TestButton {}
  const classes = new Set();
  const drawerBody = { scrollTop: 71 };
  const overlay = {
    hidden: true,
    classList: {
      add: value => classes.add(value),
      remove: value => classes.delete(value),
      contains: value => classes.has(value),
      toggle(value, enabled) { if (enabled) classes.add(value); else classes.delete(value); },
    },
    querySelector: () => null,
  };
  let mobilePagePresentations = 0;
  const context = {
    window: { innerWidth: 390, requestAnimationFrame: (callback) => callback() },
    state: {
      coverLookup: {
        drawerOpen: true,
        drawerScrollTop: 71,
        tasks: [],
        modal: { pastedImages: [] },
      },
    },
    HTMLButtonElement: TestButton,
    URLSearchParams,
    console,
    buildTrackPathSignature: () => '',
    sanitizeCoverLookupPossibleMatches: () => [],
    document: {
      body: { classList: { add() {}, remove() {} } },
      getElementById: id => ({
        'cover-lookup-modal': overlay,
        'cover-lookup-drawer-body': drawerBody,
      }[id] || null),
    },
  };
  vm.createContext(context);
  vm.runInContext(helperSource, context, { filename: helperPath });
  context.presentMobileCoverLookupPage = () => { mobilePagePresentations += 1; };
  context.renderCoverLookupModal = () => {};
  context.ensureCoverLookupPolling = () => {};
  context.refreshCoverLookupGallery = async () => { drawerBody.scrollTop = 0; };

  await context.openCoverLookupModal({ name: 'Album' }, { mobileSheet: true });

  assert.equal(mobilePagePresentations, 0);
  assert.equal(classes.has('is-mobile-sheet'), true);
  assert.equal(drawerBody.scrollTop, 71);
  context.closeCoverLookupModal();
  assert.equal(classes.has('is-mobile-sheet'), false);
});

test('ordinary mobile Cover Lookup keeps the existing mobile-page presentation', async () => {
  class TestButton {}
  const classes = new Set();
  const overlay = {
    hidden: true,
    classList: {
      add: value => classes.add(value),
      remove: value => classes.delete(value),
      contains: value => classes.has(value),
      toggle(value, enabled) { if (enabled) classes.add(value); else classes.delete(value); },
    },
    querySelector: () => null,
  };
  let mobilePagePresentations = 0;
  const context = {
    window: { innerWidth: 390 },
    state: { coverLookup: { tasks: [], modal: { pastedImages: [] } } },
    HTMLButtonElement: TestButton,
    URLSearchParams,
    console,
    buildTrackPathSignature: () => '',
    sanitizeCoverLookupPossibleMatches: () => [],
    document: {
      body: { classList: { add() {}, remove() {} } },
      getElementById: id => (id === 'cover-lookup-modal' ? overlay : null),
    },
  };
  vm.createContext(context);
  vm.runInContext(helperSource, context, { filename: helperPath });
  context.presentMobileCoverLookupPage = () => { mobilePagePresentations += 1; };
  context.renderCoverLookupModal = () => {};
  context.ensureCoverLookupPolling = () => {};
  context.refreshCoverLookupGallery = async () => {};

  await context.openCoverLookupModal({ name: 'Album' });

  assert.equal(mobilePagePresentations, 1);
  assert.equal(classes.has('is-mobile-sheet'), false);
});

test('mobile sheet swipe dismisses only after a downward threshold', () => {
  const listeners = {};
  const properties = new Map();
  const header = {
    dataset: {},
    addEventListener(type, handler) { listeners[type] = handler; },
  };
  const overlay = {
    classList: { contains: value => value === 'is-mobile-sheet' },
    querySelector: () => header,
    style: {
      setProperty(name, value) { properties.set(name, value); },
      removeProperty(name) { properties.delete(name); },
    },
  };
  const context = { window: {}, document: { getElementById: () => null }, state: { coverLookup: { modal: {} } }, console };
  vm.createContext(context);
  vm.runInContext(helperSource, context, { filename: helperPath });
  let closeCount = 0;
  context.closeCoverLookupModal = () => { closeCount += 1; };
  context.bindCoverLookupMobileSheetSwipe(overlay);

  const touch = (x, y) => ({ clientX: x, clientY: y });
  listeners.touchstart({ touches: [touch(20, 20)] });
  listeners.touchmove({ touches: [touch(22, 70)], preventDefault() {} });
  listeners.touchend();
  assert.equal(closeCount, 0);

  listeners.touchstart({ touches: [touch(20, 20)] });
  listeners.touchmove({ touches: [touch(22, 110)], preventDefault() {} });
  listeners.touchmove({ touches: [touch(140, 110)], preventDefault() {} });
  listeners.touchend();
  assert.equal(closeCount, 0);

  listeners.touchstart({ touches: [touch(20, 20)] });
  listeners.touchmove({ touches: [touch(22, 120)], preventDefault() {} });
  assert.equal(properties.get('--cover-lookup-sheet-drag-y'), '100px');
  listeners.touchend();
  assert.equal(closeCount, 1);
  assert.equal(properties.has('--cover-lookup-sheet-drag-y'), false);
});

test('opening a persisted notification renders usable cached art and loads unresolved candidates', async () => {
  class TestButton {
    setAttribute(name, value) { this[name] = String(value); }
    constructor() {
      this.hidden = false;
      this.disabled = false;
    }
  }
  const album = {
    album_artist: 'Altın Gün',
    name: 'Garip',
    year: 2026,
  };
  const candidate = {
    id: 'youtube-candidate',
    source: 'youtube',
    url: 'https://images.example/youtube.jpg',
  };
  const task = {
    id: 'persisted-generation',
    status: 'completed',
    album_payload: album,
    possible_matches: [candidate],
    best_candidate_id: candidate.id,
  };
  const idOnlyTask = {
    ...task,
    id: 'id-only-generation',
    possible_match_count: 4,
    possible_matches: [{ id: 'candidate-without-preview' }],
    best_candidate_id: 'candidate-without-preview',
  };
  let resolveGallery;
  const galleryResponse = new Promise((resolve) => { resolveGallery = resolve; });
  const overlayAttributes = new Set();
  const overlay = {
    hidden: true,
    classList: { toggle() {} },
    toggleAttribute(name, force) {
      if (force) overlayAttributes.add(name);
      else overlayAttributes.delete(name);
    },
    removeAttribute(name) { overlayAttributes.delete(name); },
  };
  const renderSnapshots = [];
  const context = {
    ButtonComponent,
    window: {},
    state: {
      coverLookup: {
        tasks: [task],
        tasksSnapshot: '',
        appliedTaskUpdateSignatures: {},
        modal: { pastedImages: [] },
      },
    },
    HTMLButtonElement: TestButton,
    URLSearchParams,
    console,
    getAlbumRequestKey: currentAlbum => `${currentAlbum.album_artist}::${currentAlbum.name}`,
    mergeCoverLookupTasksWithNotifications: (tasks) => tasks,
    showToast: () => {},
    fetch: async (url) => {
      if (url === '/utilities/cover-lookup/gallery') return galleryResponse;
      throw new Error(`Unexpected request: ${url}`);
    },
    document: {
      body: { classList: { add: () => {} } },
      getElementById: (id) => ({
        'cover-lookup-modal': overlay,
        'cover-lookup-save-remote-button': new TestButton(),
      }[id] || null),
    },
  };
  vm.createContext(context);
  vm.runInContext(helperSource, context, { filename: helperPath });
  context.renderCoverLookupModal = () => {
    renderSnapshots.push({
      loading: context.state.coverLookup.modal.loading,
      candidates: [...context.state.coverLookup.modal.possibleMatches],
      expectedRemoteCount: context.state.coverLookup.modal.expectedRemoteCount,
    });
  };
  context.renderCoverLookupDrawer = () => {};
  context.ensureCoverLookupPolling = () => {};
  context.stopCoverLookupPollingIfIdle = () => {};
  context.applyCoverLookupTaskUpdates = () => {};
  context.applyCoverLookupGalleryPayload = () => {};
  context.markCoverLookupAutomaticImprovementSeen = async () => {};
  context.cacheCoverLookupGalleryPayload(album, {
    ok: true,
    local_inventory_complete: true,
    local_covers: [{ path: 'N:/Music/Altin Gun/Garip/cover.jpg', is_active: true }],
    other_art: [],
  });

  const openPromise = context.openCoverLookupModal(album, { taskId: task.id });
  await new Promise((resolve) => setImmediate(resolve));

  assert.equal(overlay.hidden, false);
  assert.equal(
    overlayAttributes.has('data-awaiting-identity'),
    false,
    'cached notification art must be visible while the confirming refresh remains pending',
  );

  assert.ok(renderSnapshots.some((snapshot) => (
    snapshot.loading === false
    && snapshot.candidates.some((item) => item.id === candidate.id)
  )));

  context.state.coverLookup.tasks = [idOnlyTask];
  context.invalidateCoverLookupGalleryCache(album);
  const idOnlyOpenPromise = context.openCoverLookupModal(album, { taskId: idOnlyTask.id });
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(renderSnapshots.at(-1).loading, true);
  assert.equal(renderSnapshots.at(-1).expectedRemoteCount, 4);

  resolveGallery({ ok: true, json: async () => ({ ok: true }) });
  await openPromise;
  await idOnlyOpenPromise;
});

test('Cover Lookup loading markup does not invent empty artwork cards and keeps manual search usable', () => {
  let bodyMarkup = '';
  const body = { scrollTop: 0 };
  const elements = {
    'cover-lookup-modal': {},
    'cover-lookup-modal-body': body,
    'cover-lookup-modal-subtitle': { textContent: '' },
    'cover-lookup-modal-status': { textContent: '', innerHTML: '' },
  };
  const document = {
    activeElement: null,
    getElementById: (id) => elements[id] || null,
  };
  Object.defineProperty(body, 'innerHTML', {
    get: () => bodyMarkup,
    set: (markup) => {
      if (document.activeElement === elements['cover-lookup-pasted-urls']) {
        document.activeElement = null;
      }
      bodyMarkup = markup;
      if (!markup.includes('id="cover-lookup-pasted-urls"')) {
        delete elements['cover-lookup-pasted-urls'];
        return;
      }
      const value = markup.match(/id="cover-lookup-pasted-urls"[^>]*>([^<]*)<\/textarea>/)?.[1] || '';
      const input = {
        dataset: {},
        selectionEnd: 0,
        selectionStart: 0,
        value,
        focus() {
          document.activeElement = input;
        },
        replaceWith(replacement) {
          if (elements['cover-lookup-pasted-urls'] === input) {
            elements['cover-lookup-pasted-urls'] = replacement;
          }
        },
        setSelectionRange(start, end) {
          input.selectionStart = start;
          input.selectionEnd = end;
        },
      };
      elements['cover-lookup-pasted-urls'] = input;
    },
  });
  const context = {
    URLSearchParams,
    window: {},
    ButtonComponent: { renderButton: () => '<button>Extract images</button>' },
    escapeHtml: (value) => String(value || ''),
    state: {
      coverLookup: {
        tasks: [],
        modal: {
          album: { album_artist: 'Eden', name: 'Eden', year: 2008 },
          loading: true,
          localCovers: [],
          pastedImages: [],
          manualImageAttachments: [],
          otherArt: [],
          possibleMatches: [],
          currentReleases: [],
          manualUrlText: '',
        },
      },
    },
    document,
  };
  vm.createContext(context);
  vm.runInContext(helperSource, context, { filename: helperPath });
  context.scheduleDeferredCoverLookupPreviews = () => {};

  context.renderCoverLookupModal();
  const markup = body.innerHTML;

  assert.equal((markup.match(/cover-lookup-art-card-shell is-loading/g) || []).length, 0);
  assert.doesNotMatch(markup, /data-cover-lookup-loading-section="other-art"/);
  // Owner (2026-11-18): until the listing answers, LOCAL is a still heading; nothing blinks.
  assert.match(markup, /cover-lookup-gallery-resolving[^>]*>\s*<h4 class="cover-lookup-section-title">LOCAL<\/h4>/);
  assert.doesNotMatch(markup, /cover-lookup-task-loading-line/);
  assert.doesNotMatch(markup, /No local cover art found/);
  assert.match(markup, />MANUAL SEARCH</);
  assert.match(markup, /id="cover-lookup-pasted-urls"/);

  const draftUrl = 'https://images.example/manual-cover.jpg';
  const activeInput = elements['cover-lookup-pasted-urls'];
  activeInput.value = draftUrl;
  activeInput.setSelectionRange(8, 15);
  activeInput.focus();
  context.renderCoverLookupModal();

  assert.equal(context.state.coverLookup.modal.manualUrlText, draftUrl);
  assert.equal(elements['cover-lookup-pasted-urls'], activeInput);
  assert.equal(document.activeElement, activeInput);
  assert.deepEqual([activeInput.selectionStart, activeInput.selectionEnd], [8, 15]);
  assert.match(body.innerHTML, /https:\/\/images\.example\/manual-cover\.jpg/);
});

test('Cover Lookup loading markup leaves cached remote candidates to POSSIBLE MATCHES while local art resolves', () => {
  const context = {
    URLSearchParams,
    window: {},
    escapeHtml: (value) => String(value || ''),
    state: { coverLookup: { modal: {} } },
    document: { getElementById: () => null },
  };
  vm.createContext(context);
  vm.runInContext(helperSource, context, { filename: helperPath });

  const markup = context.buildCoverLookupGalleryLoadingMarkup({
    album: { album_artist: 'Artist', name: 'Album' },
    expectedRemoteCount: 2,
    possibleMatches: [{
      id: 'cached-candidate',
      source: 'youtube_music',
      url: 'https://images.example/cached.jpg',
      thumbnail_url: 'https://images.example/cached-thumb.jpg',
    }],
  });

  // FTC-COVERS-062: the cached card shows once, under POSSIBLE MATCHES, which also holds the placeholder for the
  // one still unknown (COVER-LOOKUP-INSTANT-01); REMOTE is only the album's saved remote cover.
  assert.doesNotMatch(markup, /cached-thumb\.jpg/);
  assert.doesNotMatch(markup, />REMOTE ·/);
  assert.match(markup, /cover-lookup-gallery-resolving[^>]*>\s*<h4 class="cover-lookup-section-title">LOCAL<\/h4>/);
  assert.doesNotMatch(markup, /data-cover-lookup-loading-section/);
  const withSavedRemote = context.buildCoverLookupGalleryLoadingMarkup({
    album: { album_artist: 'Artist', name: 'Album', remote_cover_url: 'https://images.example/saved.jpg' },
    expectedRemoteCount: 5,
    possibleMatches: [],
  });
  assert.match(withSavedRemote, />REMOTE · 1 image</);
  assert.equal((withSavedRemote.match(/data-cover-lookup-loading-section="remote"/g) || []).length, 1);
});

test('starting lookup publishes visible feedback before the start request settles', async () => {
  const album = {
    album_artist: 'Neal Morse',
    name: 'Sola Scriptura',
    year: 2007,
  };
  let resolveStart;
  let startRequestBody;
  const startResponse = new Promise((resolve) => { resolveStart = resolve; });
  const toastCalls = [];
  const renderSnapshots = [];
  const context = {
    window: {},
    state: {
      coverLookup: {
        tasks: [],
        tasksSnapshot: '',
        appliedTaskUpdateSignatures: {},
        modal: {
          album,
          manualBusy: false,
          statusText: '',
          pastedImages: [],
          selectedRemoteId: '',
          pendingPastedImageId: '',
        },
      },
    },
    URLSearchParams,
    console,
    mergeCoverLookupTasksWithNotifications: (tasks) => tasks,
    showToast: (...args) => toastCalls.push(args),
    fetch: async (url, options) => {
      if (url === '/utilities/cover-lookup/start') {
        startRequestBody = JSON.parse(options.body);
        return startResponse;
      }
      throw new Error(`Unexpected request: ${url}`);
    },
    document: {
      getElementById: (id) => ({
        'cover-lookup-modal': { hidden: false },
        'cover-lookup-modal-body': { querySelector: () => null },
      }[id] || null),
    },
  };
  vm.createContext(context);
  vm.runInContext(helperSource, context, { filename: helperPath });
  context.collectManualCoverLookupUrls = () => [];
  context.renderCoverLookupDrawer = () => {};
  context.renderCoverLookupModal = () => {
    renderSnapshots.push({
      manualBusy: context.state.coverLookup.modal.manualBusy,
      statusText: context.state.coverLookup.modal.statusText,
    });
  };

  const startPromise = context.startCoverLookupForAlbum(album, { taskId: 'persisted-lookup' });
  await new Promise((resolve) => setImmediate(resolve));

  assert.equal(startRequestBody.task_id, '', 'a modal search starts a new generation');

  assert.ok(renderSnapshots.some((snapshot) => (
    snapshot.manualBusy === true && snapshot.statusText === 'Cover search started.'
  )));
  assert.equal(toastCalls[0]?.[0], 'Cover search started.');
  assert.equal(toastCalls[0]?.[3]?.fixedViewport, true);

  resolveStart({
    ok: true,
    json: async () => ({
      ok: true,
      task: { id: 'accepted-task', status: 'running', album_payload: album },
    }),
  });
  await startPromise;
});

test('accepted lookup renders running feedback before follow-up reads settle', async () => {
  const album = {
    album_artist: 'Neal Morse',
    name: 'Sola Scriptura',
    year: 2007,
  };
  const acceptedTask = {
    id: 'sola-scriptura-lookup',
    status: 'pending',
    job_kind: 'save_remote_selection',
    progress: 5,
    progress_label: 'Searching providers...',
    album_payload: album,
  };
  let resolveTasksRequest;
  const tasksResponse = new Promise((resolve) => {
    resolveTasksRequest = resolve;
  });
  const toastCalls = [];
  const renderSnapshots = [];
  const context = {
    window: {},
    state: {
      coverLookup: {
        tasks: [],
        tasksSnapshot: '',
        appliedTaskUpdateSignatures: {},
        modal: {
          album,
          manualBusy: false,
          pastedImages: [],
          selectedRemoteId: '',
          pendingPastedImageId: '',
        },
      },
    },
    URLSearchParams,
    console,
    mergeCoverLookupTasksWithNotifications: (tasks) => tasks,
    showToast: (...args) => toastCalls.push(args),
    fetch: async (url) => {
      if (url === '/utilities/cover-lookup/start') {
        return {
          ok: true,
          json: async () => ({
            ok: true,
            task: acceptedTask,
            gallery: {
              local_covers: [],
              other_art: [],
              task: acceptedTask,
            },
          }),
        };
      }
      if (url === '/utilities/cover-lookup/tasks') {
        return tasksResponse;
      }
      if (url === '/utilities/cover-lookup/gallery') {
        return {
          ok: true,
          json: async () => ({ ok: true }),
        };
      }
      throw new Error(`Unexpected request: ${url}`);
    },
    document: {
      getElementById: (id) => ({
        'cover-lookup-modal': { hidden: false },
        'cover-lookup-modal-body': { querySelector: () => null },
      }[id] || null),
    },
  };
  vm.createContext(context);
  vm.runInContext(helperSource, context, { filename: helperPath });
  context.collectManualCoverLookupUrls = () => [];
  context.applyCoverLookupGalleryPayload = () => {};
  context.applyCoverLookupTaskUpdates = () => {};
  context.renderCoverLookupDrawer = () => {};
  context.renderCoverLookupModal = () => {
    renderSnapshots.push({
      manualBusy: context.state.coverLookup.modal.manualBusy,
      taskId: context.state.coverLookup.modal.taskId,
      tasks: context.state.coverLookup.tasks.map((task) => ({
        id: task.id,
        status: task.status,
        jobKind: task.job_kind,
      })),
    });
  };
  context.stopCoverLookupPollingIfIdle = () => {};

  const startPromise = context.startCoverLookupForAlbum(album);
  await new Promise((resolve) => setImmediate(resolve));

  assert.deepEqual(toastCalls.map((call) => call[0]), ['Cover search started.']);
  const acceptedToast = toastCalls[0];
  assert.equal(acceptedToast[1], 'info');
  assert.equal(acceptedToast[2], 2200);
  assert.equal(acceptedToast[3]?.placement, 'top-center');
  assert.equal(acceptedToast[3]?.fixedViewport, true);
  assert.ok(renderSnapshots.some((snapshot) => (
    snapshot.manualBusy === false
    && snapshot.taskId === acceptedTask.id
    && snapshot.tasks.some((task) => task.id === acceptedTask.id
      && task.status === 'running'
      && task.jobKind === 'candidate_lookup')
  )));

  resolveTasksRequest({
    ok: true,
    json: async () => ({ ok: true, tasks: [acceptedTask] }),
  });
  await startPromise;
});

test('start response cannot hydrate a later Cover Lookup modal session', async () => {
  const album = {
    album_artist: 'Neal Morse',
    name: 'Sola Scriptura',
    year: 2007,
  };
  let resolveStartRequest;
  const startResponse = new Promise((resolve) => { resolveStartRequest = resolve; });
  const context = {
    window: {},
    state: {
      coverLookup: {
        tasks: [],
        modal: { album, pastedImages: [], manualBusy: false },
      },
    },
    URLSearchParams,
    console,
    mergeCoverLookupTasksWithNotifications: (tasks) => tasks,
    showToast: () => {},
    fetch: async (url) => {
      if (url === '/utilities/cover-lookup/start') return startResponse;
      throw new Error(`Unexpected request: ${url}`);
    },
    document: {
      getElementById: (id) => ({
        'cover-lookup-modal': { hidden: false },
        'cover-lookup-modal-body': { querySelector: () => null },
      }[id] || null),
    },
  };
  vm.createContext(context);
  vm.runInContext(helperSource, context, { filename: helperPath });
  context.collectManualCoverLookupUrls = () => [];
  context.renderCoverLookupDrawer = () => {};
  context.renderCoverLookupModal = () => {};
  let appliedGalleries = 0;
  context.applyCoverLookupGalleryPayload = () => { appliedGalleries += 1; };

  const pending = context.startCoverLookupForAlbum(album);
  vm.runInContext('coverLookupModalSession += 1', context);
  resolveStartRequest({
    ok: true,
    json: async () => ({
      ok: true,
      task: { id: 'stale-lookup', status: 'running', album_payload: album },
      gallery: { local_covers: [], other_art: [] },
    }),
  });
  await pending;

  assert.equal(appliedGalleries, 0);
});

test('background lookup marks its trigger busy before the start request settles', async () => {
  const album = {
    album_artist: 'Neal Morse',
    name: 'Sola Scriptura',
    year: 2007,
  };
  let resolveStartRequest;
  const startResponse = new Promise((resolve) => {
    resolveStartRequest = resolve;
  });
  const attributes = new Map();
  const triggerButton = {
    disabled: false,
    setAttribute(name, value) {
      attributes.set(name, value);
    },
    removeAttribute(name) {
      attributes.delete(name);
    },
  };
  const context = {
    ButtonComponent,
    window: {},
    state: {
      coverLookup: {
        tasks: [],
        tasksSnapshot: '',
        appliedTaskUpdateSignatures: {},
        modal: { pastedImages: [] },
      },
    },
    URLSearchParams,
    console,
    mergeCoverLookupTasksWithNotifications: (tasks) => tasks,
    showToast: () => {},
    fetch: async (url) => {
      if (url === '/utilities/cover-lookup/start') return startResponse;
      if (url === '/utilities/cover-lookup/tasks') {
        return { ok: true, json: async () => ({ ok: true, tasks: [] }) };
      }
      throw new Error(`Unexpected request: ${url}`);
    },
    document: {
      getElementById: () => null,
    },
  };
  vm.createContext(context);
  vm.runInContext(helperSource, context, { filename: helperPath });
  context.renderCoverLookupDrawer = () => {};
  context.ensureCoverLookupPolling = () => {};
  let taskReloads = 0;
  let taskReloadOptions = null;
  context.loadCoverLookupTasks = async (options) => {
    taskReloads += 1;
    taskReloadOptions = options;
  };

  const startPromise = context.startCoverLookupForAlbum(album, {
    backgroundOnly: true,
    triggerButton,
  });

  assert.equal(triggerButton.disabled, true);
  assert.equal(attributes.get('aria-busy'), 'true');

  resolveStartRequest({
    ok: true,
    json: async () => ({
      ok: true,
      task: {
        id: 'sola-scriptura-lookup',
        status: 'running',
        album_payload: album,
      },
    }),
  });
  await startPromise;

  assert.equal(triggerButton.disabled, false);
  assert.equal(attributes.has('aria-busy'), false);
  assert.equal(taskReloads, 1, 'background lookup keeps its immediate status refresh');
  assert.equal(
    taskReloadOptions?.mergeFirstPage,
    true,
    'the status refresh must retain the accepted task until persistence catches up',
  );
});

test('retry immediately shows the existing notification as searching without adding another card', async () => {
  const album = {
    album_artist: 'Eden',
    name: 'Perelandra',
    year: 1980,
  };
  const interruptedTask = {
    id: 'eden-interrupted-task',
    status: 'failed',
    result_kind: 'interrupted',
    progress_label: 'Interrupted',
    job_kind: 'save_remote_selection',
    album_payload: album,
  };
  let resolveStartRequest;
  const startResponse = new Promise((resolve) => { resolveStartRequest = resolve; });
  const renderSnapshots = [];
  const context = {
    window: {},
    state: {
      coverLookup: {
        tasks: [interruptedTask],
        tasksSnapshot: '',
        appliedTaskUpdateSignatures: {},
        modal: { pastedImages: [] },
      },
    },
    URLSearchParams,
    console,
    mergeCoverLookupTasksWithNotifications: (tasks) => tasks,
    showToast: () => {},
    fetch: async (url, options) => {
      if (url === '/utilities/cover-lookup/start') {
        assert.equal(JSON.parse(options.body).task_id, interruptedTask.id);
        return startResponse;
      }
      throw new Error(`Unexpected request: ${url}`);
    },
    document: { getElementById: () => null },
  };
  vm.createContext(context);
  vm.runInContext(helperSource, context, { filename: helperPath });
  context.renderCoverLookupDrawer = () => {
    renderSnapshots.push(context.state.coverLookup.tasks.map((task) => ({
      id: task.id,
      status: task.status,
      progressLabel: task.progress_label,
      jobKind: task.job_kind,
    })));
  };
  context.loadCoverLookupTasks = async () => {};

  const retryPromise = context.startCoverLookupForAlbum(album, {
    backgroundOnly: true,
    taskId: interruptedTask.id,
  });

  assert.deepEqual(renderSnapshots.at(-1), [{
    id: interruptedTask.id,
    status: 'running',
    progressLabel: 'Searching...',
    jobKind: 'candidate_lookup',
  }]);

  resolveStartRequest({
    ok: true,
    json: async () => ({
      ok: true,
      task: { ...interruptedTask, status: 'pending', progress_label: 'Queued' },
    }),
  });
  await retryPromise;

  assert.equal(context.state.coverLookup.tasks.length, 1);
  assert.equal(context.state.coverLookup.tasks[0].id, interruptedTask.id);
  assert.equal(context.state.coverLookup.tasks[0].status, 'running');
  assert.equal(context.state.coverLookup.tasks[0].progress_label, 'Searching...');
  assert.equal(context.state.coverLookup.tasks[0].job_kind, 'candidate_lookup');
});


test('gallery responses cannot overwrite another album or a newer gallery request', async () => {
  const requests = [], applied = [];
  const context = vm.createContext({
    document: { getElementById: () => null },
    state: { coverLookup: { modal: { album: { key: 'first' } } } }, console,
    fetch: () => new Promise(resolve => requests.push(resolve)),
    showToast: () => { throw new Error('Stale requests must not notify'); },
  });
  vm.runInContext(helperSource, context);
  context.renderCoverLookupModal = () => {};
  context.applyCoverLookupGalleryPayload = data => applied.push(data.id);
  context.markCoverLookupAutomaticImprovementSeen = () => new Promise(() => {});
  const first = context.refreshCoverLookupGallery();
  context.state.coverLookup.modal.album = { key: 'second' };
  const second = context.refreshCoverLookupGallery();
  requests[1]({ ok: true, json: async () => ({ ok: true, id: 'second' }) });
  await second;
  assert.equal(context.state.coverLookup.modal.loading, false, 'mark-seen must not delay gallery display');
  requests[0]({ ok: true, json: async () => ({ ok: true, id: 'first' }) });
  await first;
  assert.deepEqual(applied, ['second']);
  const older = context.refreshCoverLookupGallery();
  const newer = context.refreshCoverLookupGallery();
  requests[3]({ ok: true, json: async () => ({ ok: true, id: 'newer' }) });
  await newer;
  requests[2]({ ok: true, json: async () => ({ ok: true, id: 'older' }) });
  await older;
  assert.deepEqual(applied, ['second', 'newer']);
});

test('latest optimistic local cover remains selected across stale gallery reconciliation', () => {
  const context = vm.createContext({
    document: { getElementById: () => null },
    state: { coverLookup: { modal: { album: null } } },
    console,
    getAlbumRequestKey: album => album.key,
  });
  vm.runInContext(helperSource, context, { filename: helperPath });

  const existingAlbum = { key: 'existing-cover' };
  const existingGallery = {
    local_covers: [
      { candidate_cover_ref: '/covers/old.jpg', is_active: true },
      { candidate_cover_ref: '/covers/existing.jpg', is_active: false },
    ],
    active_cover_ref: '/covers/old.jpg',
    selected_source_cover_ref: '/covers/old.jpg',
  };
  context.cacheCoverLookupGalleryPayload(existingAlbum, existingGallery);
  context.cacheOptimisticLocalCoverGallery(existingAlbum, { candidate_cover_ref: '/covers/existing.jpg' });
  const reconciledExisting = context.reconcileCoverLookupLocalInventory(
    existingAlbum,
    existingGallery,
    false,
  );
  assert.equal(reconciledExisting.selected_source_cover_ref, '/covers/existing.jpg');

  const addedAlbum = { key: 'two-added-covers' };
  const staleGallery = {
    local_covers: [{ candidate_cover_ref: '/covers/old.jpg', is_active: true }],
    active_cover_ref: '/covers/old.jpg',
    selected_source_cover_ref: '/covers/old.jpg',
  };
  context.cacheCoverLookupGalleryPayload(addedAlbum, staleGallery);
  context.cacheOptimisticLocalCoverGallery(addedAlbum, { candidate_cover_ref: '/covers/first-new.jpg' });
  context.cacheOptimisticLocalCoverGallery(addedAlbum, { candidate_cover_ref: '/covers/second-new.jpg' });
  const reconciledAdded = context.reconcileCoverLookupLocalInventory(addedAlbum, staleGallery, false);
  assert.equal(reconciledAdded.selected_source_cover_ref, '/covers/second-new.jpg');
  assert.deepEqual(
    Array.from(reconciledAdded.local_covers, cover => cover.candidate_cover_ref),
    ['/covers/first-new.jpg', '/covers/old.jpg', '/covers/second-new.jpg'],
  );
});

// FTC-COVERS-028 (owner 2026-11-15): a reopen while a pasted save over cover.jpg is still in flight shows the
// new picture as the selected cover.jpg card, even though the listing still names the replaced cover.jpg and
// the album's earlier linked remote cover.
test('a pasted save in flight over cover.jpg stays the selected card until the saved file is listed', () => {
  const context = vm.createContext({
    document: { getElementById: () => null },
    state: { coverLookup: { modal: { album: null } } },
    console,
    getAlbumRequestKey: album => album.key,
  });
  vm.runInContext(helperSource, context, { filename: helperPath });

  const album = { key: 'pasted-over-cover-jpg' };
  const stale = {
    local_covers: [
      { candidate_cover_ref: '/a/cover.png', is_active: false },
      { candidate_cover_ref: '/a/cover.jpg', sha256: 'OLD', cover_revision: 'old', width: 245, height: 230, is_active: false },
    ],
    active_cover_ref: '/a/cover.jpg',
    selected_source_cover_ref: '',
    remote_cover: { id: 'saved-remote:x', url: 'https://example.test/x.jpg' },
  };
  context.cacheCoverLookupGalleryPayload(album, stale);
  context.cacheOptimisticLocalCoverGallery(album, {
    candidate_cover_ref: '/a/cover.jpg',
    preview_url: 'data:image/png;base64,NEW',
    filename: 'cover.jpg',
    width: 512,
    height: 512,
    pending_save: true,
  });

  const held = context.reconcileCoverLookupLocalInventory(album, stale, true);
  const card = held.local_covers.find(cover => cover.candidate_cover_ref === '/a/cover.jpg');
  assert.equal(held.selected_source_cover_ref, '/a/cover.jpg');
  assert.equal(held.remote_cover, null);
  assert.equal(card.is_active, true);
  assert.equal(card.preview_url, 'data:image/png;base64,NEW');
  assert.equal(card.sha256, undefined, 'the hash of the replaced file never names the new picture');
  assert.equal(held.local_covers.filter(cover => cover.candidate_cover_ref === '/a/cover.jpg').length, 1);
  // A second reopen while the save is still held is not confirmed by the same stale listing either.
  assert.equal(context.reconcileCoverLookupLocalInventory(album, stale, true).selected_source_cover_ref, '/a/cover.jpg');
});

test('authoritative latest cover stays selected while an older addition remains pending', () => {
  const context = vm.createContext({
    document: { getElementById: () => null },
    state: { coverLookup: { modal: { album: null } } },
    console,
    getAlbumRequestKey: album => album.key,
  });
  vm.runInContext(helperSource, context, { filename: helperPath });

  const album = { key: 'latest-confirmed-first-pending' };
  const originalGallery = {
    local_covers: [{ candidate_cover_ref: '/covers/old.jpg', is_active: true }],
    active_cover_ref: '/covers/old.jpg',
    selected_source_cover_ref: '/covers/old.jpg',
  };
  context.cacheCoverLookupGalleryPayload(album, originalGallery);
  context.cacheOptimisticLocalCoverGallery(album, { candidate_cover_ref: '/covers/first-new.jpg' });
  context.cacheOptimisticLocalCoverGallery(album, { candidate_cover_ref: '/covers/latest-new.jpg' });

  const reconciled = context.reconcileCoverLookupLocalInventory(album, {
    ...originalGallery,
    local_covers: [
      { candidate_cover_ref: '/covers/latest-new.jpg', is_active: true },
      { candidate_cover_ref: '/covers/old.jpg', is_active: false },
    ],
    active_cover_ref: '/covers/latest-new.jpg',
    selected_source_cover_ref: '/covers/latest-new.jpg',
  }, true);

  assert.equal(reconciled.selected_source_cover_ref, '/covers/latest-new.jpg');
  assert.equal(
    reconciled.local_covers.find(cover => cover.is_active)?.candidate_cover_ref,
    '/covers/latest-new.jpg',
  );
  assert.ok(
    reconciled.local_covers.some(cover => cover.candidate_cover_ref === '/covers/first-new.jpg'),
    'the older pending addition remains visible without owning selection',
  );
});

test('selected path echo cannot confirm an optimistic cover absent from local inventory', () => {
  const context = vm.createContext({
    document: { getElementById: () => null },
    state: { coverLookup: { modal: { album: null } } },
    console,
    getAlbumRequestKey: album => album.key,
  });
  vm.runInContext(helperSource, context, { filename: helperPath });

  const album = { key: 'delayed-selected-cover' };
  const originalGallery = {
    local_covers: [{ candidate_cover_ref: '/covers/old.jpg', is_active: true }],
    active_cover_ref: '/covers/old.jpg',
    selected_source_cover_ref: '/covers/old.jpg',
  };
  context.cacheCoverLookupGalleryPayload(album, originalGallery);
  context.cacheOptimisticLocalCoverGallery(album, { candidate_cover_ref: '/covers/first-new.jpg' });
  context.cacheOptimisticLocalCoverGallery(album, { candidate_cover_ref: '/covers/latest-new.jpg' });

  const reconciled = context.reconcileCoverLookupLocalInventory(album, {
    ...originalGallery,
    active_cover_ref: '/covers/latest-new.jpg',
    selected_source_cover_ref: '/covers/latest-new.jpg',
  }, true);

  assert.equal(reconciled.selected_source_cover_ref, '/covers/latest-new.jpg');
  assert.equal(
    reconciled.local_covers.find(cover => cover.is_active)?.candidate_cover_ref,
    '/covers/latest-new.jpg',
  );
});

function loadCapabilityCoverRoute(actions, { initial = false, parent = false } = {}) {
  const effects = [];
  const album = { key: 'one', name: 'Album', album_artist: 'Artist' };
  const overlay = { hidden: true };
  const descriptor = { kind: 'cover-lookup', albumKey: 'one', title: 'Album' };
  const parentPage = { kind: 'album', albumKey: 'one', title: 'Album' };
  const location = { href: 'https://example.test/?surface=albums&mobile_page=cover-lookup&mobile_album=one' };
  const history = {
    state: { mobilePages: parent ? [parentPage, descriptor] : [descriptor], albumHavenNavigationPosition: 3 },
    replaceState(value, _title, url) { this.state = value; location.href = String(url); effects.push('history'); },
    pushState() { assert.fail('restoration must not push a new history entry'); },
  };
  const document = {
    readyState: 'loading', addEventListener() {}, createComment: () => ({}),
    documentElement: { dataset: {}, style: { setProperty() {} } },
    body: { classList: { add: () => effects.push('body'), remove() {} } },
    getElementById: id => ({
      'mobile-navigation': {}, 'cover-lookup-modal': overlay,
      'capability-bootstrap': { textContent: JSON.stringify({ allowed_actions: actions,
        denied_selectors: ['#cover-lookup-modal'] }) },
    }[id] || null),
  };
  const context = vm.createContext({
    window: { document, innerWidth: 390, location, history, addEventListener() {},
      matchMedia: () => ({ addEventListener() {} }) },
    document, URL, console, HTMLButtonElement: class {},
    state: { utility: { activeTab: 'appearance' }, coverLookup: { tasks: [], modal: { pastedImages: [], retained: true } } },
    getIndexedAlbum: () => album, buildTrackPathSignature: () => 'one',
  });
  if (actions !== undefined) vm.runInContext(fs.readFileSync(path.join(__dirname,
    '../../../music_app/static/js/capability-ui.js'), 'utf8'), context);
  vm.runInContext(fs.readFileSync(path.join(__dirname,
    '../../../music_app/static/js/runtime/mobile-navigation.js'), 'utf8'), context);
  vm.runInContext(helperSource, context, { filename: helperPath });
  context.promoteVisibleMobileDialogs = () => {};
  context.syncMobilePageShell = () => {};
  context.presentMobileCoverLookupPage = () => {
    effects.push('present');
    vm.runInContext("mobilePageState.pages.push({ kind: 'cover-lookup', albumKey: 'one' })", context);
  };
  context.renderCoverLookupModal = () => effects.push('render');
  context.ensureCoverLookupPolling = () => effects.push('poll');
  context.loadCoverLookupTasks = async () => effects.push('tasks');
  context.refreshCoverLookupGallery = async () => effects.push('gallery');
  if (parent) vm.runInContext("mobilePageState.pages.push({ kind: 'album', albumKey: 'one', title: 'Album' })", context);
  const restore = () => initial ? context.initMobileNavigation() : context.handleMobilePagePopState();
  return { context, effects, overlay, history, location, restore };
}

for (const initial of [true, false]) {
  test(`denied Cover Lookup ${initial ? 'initial URL' : 'history child'} preserves parent without page, session, polling or request effects`, async () => {
    const f = loadCapabilityCoverRoute({ 'library.covers.lookup': false }, { initial, parent: !initial });
    const before = JSON.stringify(f.context.state.coverLookup);
    const session = vm.runInContext('coverLookupModalSession', f.context);
    f.restore();
    await new Promise(resolve => setImmediate(resolve));
    assert.deepEqual(f.effects, ['history']);
    assert.equal(JSON.stringify(f.context.state.coverLookup), before);
    assert.equal(vm.runInContext('coverLookupModalSession', f.context), session);
    assert.equal(f.overlay.hidden, true);
    assert.deepEqual(Array.from(f.history.state.mobilePages, page => page.kind), initial ? [] : ['album']);
    const url = new URL(f.location.href);
    assert.equal(url.searchParams.get('mobile_page'), initial ? null : 'album');
    assert.equal(url.searchParams.get('surface'), 'albums');
    assert.equal(f.history.state.albumHavenNavigationPosition, 3);
  });
}

for (const actions of [{ 'library.covers.lookup': true }, undefined]) {
  test(`allowed Cover Lookup restoration opens its page and starts existing loaders (${actions ? 'granted' : 'legacy'})`, async () => {
    const f = loadCapabilityCoverRoute(actions, { initial: true });
    f.restore();
    await new Promise(resolve => setImmediate(resolve));
    // The gallery request leaves first, so its round trip overlaps the first render.
    assert.deepEqual(f.effects, ['present', 'body', 'gallery', 'render', 'history', 'poll']);
    assert.equal(f.overlay.hidden, false);
    assert.equal(f.context.state.coverLookup.modal.album.key, 'one');
    assert.equal(vm.runInContext('coverLookupModalSession', f.context), 1);
    assert.deepEqual(Array.from(f.history.state.mobilePages, page => page.kind), ['cover-lookup']);
    assert.equal(new URL(f.location.href).searchParams.get('mobile_page'), 'cover-lookup');
  });
}

function renderRunningSearchModal(modalOverrides = {}) {
  const body = { innerHTML: '', scrollTop: 0, querySelector: () => null };
  const elements = { 'cover-lookup-modal': { hidden: false, classList: { toggle() {} } }, 'cover-lookup-modal-body': body };
  const context = {
    window: {}, URLSearchParams, console,
    ButtonComponent: { renderButton: () => '<button>Extract images</button>' },
    escapeHtml: value => String(value ?? ''),
    buildSmallAlertHtml: () => '',
    buildCoverUrl: ref => `/cover?ref=${ref}`,
    state: { coverLookup: {
      tasks: [{ id: 'search', status: 'running', progress: 40, progress_label: 'Searching providers...' }],
      modal: {
        album: { album_artist: 'Artist', name: 'Album' },
        taskId: 'search', localCovers: [{ filename: 'front.jpg', candidate_cover_ref: 'ref:front' }],
        pastedImages: [], manualImageAttachments: [], otherArt: [], currentReleases: [], manualUrlText: '',
        possibleMatches: [{ id: 'cand-1', url: 'https://images.example/one.jpg', source: 'direct_url', lookup_group: 'services', art_kind: 'cover', filename: 'Candidate one' }],
        ...modalOverrides,
      },
    } },
    document: { activeElement: null, getElementById: id => elements[id] || null },
  };
  vm.createContext(context);
  vm.runInContext(helperSource, context, { filename: helperPath });
  context.scheduleDeferredCoverLookupPreviews = () => {};
  context.renderCoverLookupModal();
  return body.innerHTML;
}

function assertProgressBelowCandidates(markup) {
  const local = markup.indexOf('front.jpg');
  const candidate = markup.indexOf('data-select-remote-cover="cand-1"');
  const progress = markup.indexOf('class="cover-lookup-search-progress"');
  const manual = markup.indexOf('>MANUAL SEARCH<');
  assert.ok(local >= 0 && candidate >= 0 && progress >= 0 && manual >= 0, 'every part renders');
  assert.ok(local < candidate, 'local covers stay above the remote candidates');
  assert.ok(candidate < progress, 'candidates appear above the search progress');
  assert.ok(progress < manual, 'the progress and manual search close the dialog');
  assert.equal(markup.slice(progress).includes('data-select-remote-cover='), false, 'no candidate renders below the progress');
}

test('owner 2026-11-18: the search progress stays at the bottom with candidates above it', () => {
  assertProgressBelowCandidates(renderRunningSearchModal());
});

test('owner 2026-11-18: the search progress stays at the bottom during a manual search', () => {
  assertProgressBelowCandidates(renderRunningSearchModal({
    manualBusy: true,
    manualPendingCount: 1,
    manualUrlText: 'https://images.example/manual.jpg',
  }));
});


test('UI-5: merging a split release back with only its moved tracks known opens the merged album, not the chooser', async () => {
  const trackPath = (n) => `N:/Music/DDT/Remixes/${String(n).padStart(2, '0')}.flac`;
  const all = Array.from({ length: 11 }, (_, index) => ({ path: trackPath(index + 1) }));
  // Keys exactly as sandbox2's page built them (2026-11-15): with and without the year suffix.
  const original = { album_id: 40, key: 'ддт::ремиксы::year::2000', name: 'Ремиксы', album_artist: 'ДДТ', year: 2000, tracks: all };
  const remixes = { key: 'ддт::ремиксы::year::2000', name: 'Ремиксы', album_artist: 'ДДТ', year: 2000, tracks: all.slice(5) };
  const remixes2 = { key: 'ддт::ремиксы2', name: 'Ремиксы2', album_artist: 'ДДТ', year: 2000, tracks: all.slice(0, 5) };
  const overlay = { hidden: true, classList: { toggle() {} }, toggleAttribute() {}, removeAttribute() {} };
  const context = {
    window: {}, URLSearchParams, console, ButtonComponent, HTMLButtonElement: class {},
    state: { coverLookup: { tasks: [{ id: 't1', album_payload: { ...original } }], modal: { pastedImages: [] } } },
    getAlbumTrackPaths: album => new Set((album?.tracks || []).map(item => item.path)),
    mergeCoverLookupTasksWithNotifications: tasks => tasks,
    document: { body: { classList: { add() {} } }, getElementById: id => (id === 'cover-lookup-modal' ? overlay : null) },
  };
  vm.createContext(context);
  vm.runInContext(helperSource, context, { filename: helperPath });
  const choosers = [];
  context.presentCoverLookupSplitChoice = async current => choosers.push(current);
  context.renderCoverLookupModal = () => {};
  context.refreshCoverLookupGallery = async () => {};
  context.ensureCoverLookupPolling = () => {};

  context.recordCoverLookupOptimisticSplit(original, [remixes, remixes2]);
  await context.openCoverLookupModal(context.state.coverLookup.tasks[0].album_payload, { taskId: 't1' });
  assert.equal(choosers.length, 1, 'right after the split the chooser opens');

  // Merge from a compact gallery card: the edited album only holds the 5 moved tracks.
  context.recordCoverLookupOptimisticSplit(remixes2, [{ key: 'ддт::ремиксы', name: 'Ремиксы', album_artist: 'ДДТ', year: 2000, tracks: all.slice(0, 5) }]);
  const task = context.state.coverLookup.tasks[0];
  await context.openCoverLookupModal(task.album_payload, { taskId: 't1' });
  assert.equal(choosers.length, 1, 'after merging back no split chooser opens');
  assert.equal(task.album, 'Ремиксы');
  assert.equal(new Set(Array.from(task.album_payload.track_paths)).size, 11);
});


test('BUGFIX-05: a search progress poll does not discard the gallery read an open is waiting on', async () => {
  const resolvers = [];
  const overlay = { hidden: false, classList: { toggle() {}, contains: () => false }, toggleAttribute() {}, removeAttribute() {}, setAttribute() {}, hasAttribute: () => false };
  const album = { album_id: 7, key: 'a::b', name: 'B', album_artist: 'A', tracks: [{ path: 'N:/A/B/01.flac' }] };
  const context = {
    window: {}, URLSearchParams, console: { ...console, log() {} }, ButtonComponent, HTMLButtonElement: class {},
    setTimeout: () => 0, clearTimeout() {},
    state: { coverLookup: { tasks: [], modal: { album, taskId: 't1', pastedImages: [], localCovers: [] } } },
    getAlbumTrackPaths: value => new Set((value?.tracks || []).map(item => item.path)),
    mergeCoverLookupTasksWithNotifications: tasks => tasks,
    showToast() {},
    fetch: () => new Promise((resolve) => resolvers.push(resolve)),
    document: { body: { classList: { add() {} } }, getElementById: id => (id === 'cover-lookup-modal' ? overlay : null) },
  };
  vm.createContext(context);
  vm.runInContext(helperSource, context, { filename: helperPath });
  const applied = [];
  context.applyCoverLookupGalleryPayload = payload => applied.push(payload.marker);
  context.renderCoverLookupModal = () => {};
  context.markCoverLookupAutomaticImprovementSeen = async () => {};
  const answer = marker => ({ ok: true, json: async () => ({ ok: true, marker }) });

  const opening = context.refreshCoverLookupGallery(false);
  // Two progress polls arrive while the opening read is still running.
  await context.refreshCoverLookupGallery(false, { coalesce: true });
  await context.refreshCoverLookupGallery(false, { coalesce: true });
  assert.equal(resolvers.length, 1, 'the polls join the read in flight');
  resolvers[0](answer('opening'));
  await opening;
  assert.deepEqual(applied, ['opening'], 'the opening read is shown, not discarded');
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(resolvers.length, 2, 'one more read follows for the polls');
  resolvers[1](answer('after-polls'));
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(applied, ['opening', 'after-polls']);
});


test('UI-5: a split opens the chooser from a notification the server listed without track paths', async () => {
  const trackPath = (n) => `N:/Music/DDT/Remixes/${String(n).padStart(2, '0')}.flac`;
  const all = Array.from({ length: 11 }, (_, index) => ({ path: trackPath(index + 1) }));
  // The Edit Tags album knows every track; the server's task list drops tracks and spells the key without the year.
  const original = { album_id: 40, key: 'ддт::ремиксы::year::2000', name: 'Ремиксы', album_artist: 'ДДТ', year: 2000, tracks: all };
  const listed = { album_id: 40, key: 'ддт::ремиксы', name: 'Ремиксы', album_artist: 'ДДТ', year: 2000 };
  const remixes = { key: 'ддт::ремиксы::year::2000', name: 'Ремиксы', album_artist: 'ДДТ', year: 2000, tracks: all.slice(5) };
  const remixes2 = { key: 'ддт::ремиксы2', name: 'Ремиксы2', album_artist: 'ДДТ', year: 2000, tracks: all.slice(0, 5) };
  const overlay = { hidden: true, classList: { toggle() {} }, toggleAttribute() {}, removeAttribute() {} };
  const context = {
    window: {}, URLSearchParams, console, ButtonComponent, HTMLButtonElement: class {},
    state: { coverLookup: { tasks: [{ id: 't1', album_payload: { ...listed } }], modal: { pastedImages: [] } } },
    getAlbumTrackPaths: album => new Set((album?.tracks || []).map(item => item.path)),
    mergeCoverLookupTasksWithNotifications: tasks => tasks,
    document: { body: { classList: { add() {} } }, getElementById: id => (id === 'cover-lookup-modal' ? overlay : null) },
  };
  vm.createContext(context);
  vm.runInContext(helperSource, context, { filename: helperPath });
  const choosers = [];
  context.presentCoverLookupSplitChoice = async current => choosers.push(current);
  context.renderCoverLookupModal = () => {};
  context.refreshCoverLookupGallery = async () => {};
  context.ensureCoverLookupPolling = () => {};

  context.recordCoverLookupOptimisticSplit(original, [remixes, remixes2]);
  await context.openCoverLookupModal(context.state.coverLookup.tasks[0].album_payload, { taskId: 't1' });
  assert.equal(choosers.length, 1, 'right after the split the notification opens the chooser');
  assert.equal(choosers[0].length, 2);

  // A later poll returns the same compact task; it must stay split.
  context.state.coverLookup.tasks = context.reconcileCoverLookupOptimisticIdentityTasks([{ id: 't1', album_payload: { ...listed } }]);
  await context.openCoverLookupModal(context.state.coverLookup.tasks[0].album_payload, { taskId: 't1' });
  assert.equal(choosers.length, 2, 'after a task poll the notification still opens the chooser');

  // Merging back from the compact card opens the merged album, never the chooser.
  context.recordCoverLookupOptimisticSplit(remixes2, [{ key: 'ддт::ремиксы', name: 'Ремиксы', album_artist: 'ДДТ', year: 2000, tracks: all.slice(0, 5) }]);
  await context.openCoverLookupModal(context.state.coverLookup.tasks[0].album_payload, { taskId: 't1' });
  assert.equal(choosers.length, 2, 'after merging back no split chooser opens');
  assert.equal(context.state.coverLookup.tasks[0].album, 'Ремиксы');
});


function loadOptimisticMergeWithLaggingSplit() {
  const trackPath = (n) => `N:/Music/DDT/Remixes/${String(n).padStart(2, '0')}.flac`;
  const all = Array.from({ length: 11 }, (_, index) => ({ path: trackPath(index + 1) }));
  const original = { album_id: 40, key: 'ддт::ремиксы::year::2000', name: 'Ремиксы', album_artist: 'ДДТ', year: 2000, tracks: all };
  const remixes = { key: 'ддт::ремиксы::year::2000', name: 'Ремиксы', album_artist: 'ДДТ', year: 2000, tracks: all.slice(5) };
  const remixes2 = { key: 'ддт::ремиксы2', name: 'Ремиксы2', album_artist: 'ДДТ', year: 2000, tracks: all.slice(0, 5) };
  const overlay = { hidden: true, classList: { toggle() {}, contains: () => false }, toggleAttribute() {}, removeAttribute() {}, setAttribute() {}, hasAttribute: () => false };
  const timers = new Map();
  let nextTimer = 0;
  const context = {
    window: {}, URLSearchParams, console, ButtonComponent, HTMLButtonElement: class {},
    setTimeout: (fn) => { nextTimer += 1; timers.set(nextTimer, fn); return nextTimer; },
    clearTimeout: (id) => { timers.delete(id); },
    state: { coverLookup: { tasks: [{ id: 't1', album_payload: { ...original } }], modal: { pastedImages: [] } } },
    getAlbumTrackPaths: album => new Set((album?.tracks || []).map(item => item.path)),
    mergeCoverLookupTasksWithNotifications: tasks => tasks,
    showToast() {},
    fetch: async () => ({ ok: false, json: async () => ({ ok: false, resolution_kind: 'album_split',
      current_releases: [{ album_id: 40, key: 'ддт::ремиксы::year::2000', name: 'Ремиксы', track_count: 6 }, { album_id: 41, key: 'ддт::ремиксы2', name: 'Ремиксы2', track_count: 5 }] }) }),
    document: { body: { classList: { add() {} } }, getElementById: id => (id === 'cover-lookup-modal' ? overlay : null) },
  };
  vm.createContext(context);
  vm.runInContext(helperSource, context, { filename: helperPath });
  const choosers = [];
  context.presentCoverLookupSplitChoice = async current => choosers.push(current);
  context.renderCoverLookupModal = () => {};
  context.renderCoverLookupDrawer = () => {};
  context.ensureCoverLookupPolling = () => {};
  context.recordCoverLookupOptimisticSplit(original, [remixes, remixes2]);
  context.recordCoverLookupOptimisticSplit(remixes2, [{ key: 'ддт::ремиксы', name: 'Ремиксы', album_artist: 'ДДТ', year: 2000, tracks: all.slice(0, 5) }]);
  context.state.coverLookup.modal.album = context.state.coverLookup.tasks[0].album_payload;
  context.state.coverLookup.modal.taskId = 't1';
  return { context, choosers, timers };
}

test('UI-5: a server still reporting the split never opens the chooser over an optimistic merge', async () => {
  const { context, choosers, timers } = loadOptimisticMergeWithLaggingSplit();
  await context.refreshCoverLookupGallery(false);
  assert.equal(choosers.length, 0, 'the merge the page already made wins over the server lagging behind');
  assert.equal(timers.size, 1, 'the gallery is asked again until the server has the merge');
});

// Review fix (release 0.12.0): each lagging split answer used to start its own untracked 2 s refresh.
test('lagging split answers keep one retry, and closing the lookup cancels it', async () => {
  const { context, timers } = loadOptimisticMergeWithLaggingSplit();
  for (let answer = 0; answer < 4; answer += 1) await context.refreshCoverLookupGallery(false, { coalesce: true });
  assert.equal(timers.size, 1, 'one retry however many split answers arrive');
  context.closeCoverLookupModal({ immediate: true });
  assert.equal(timers.size, 0, 'closing the lookup cancels the retry');
});


test('BUGFIX-19: the selected cover shows its picture in the first loading card; the rest stay placeholders', () => {
  const escapeHtml = (value) => String(value).replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/</g, '&lt;');
  const context = { window: {}, URLSearchParams, console, ButtonComponent, HTMLButtonElement: class {}, escapeHtml, document: { body: { classList: { add() {} } }, getElementById: () => null }, state: { coverLookup: { tasks: [], modal: {} } } };
  vm.createContext(context);
  vm.runInContext(helperSource, context, { filename: helperPath });
  const markup = context.buildCoverLookupGalleryLoadingCards('local', 3, '/cover?path=a&size=480');
  const cards = markup.split('cover-lookup-art-card-shell is-loading').slice(1);
  assert.equal(cards.length, 3);
  assert.match(cards[0], /<img class="cover-lookup-art-preview-image" src="\/cover\?path=a&amp;size=480"/);
  assert.ok(cards.slice(1).every((card) => !card.includes('<img')));
});

// COVER-LOOKUP-FIRST-OPEN: opening from a notification card waited for the first render and the drawer's
// scroll restore (a forced layout of the open drawer) before the gallery request even left.
test('opening Cover Look Up sends its gallery request before the first render and drawer scroll restore', async () => {
  class TestButton {}
  const events = [];
  const overlay = { hidden: true, classList: { toggle() {} }, toggleAttribute() {}, removeAttribute() {} };
  const drawerBody = {
    set scrollTop(_value) { events.push('drawer-scroll-restore'); },
    get scrollTop() { return 0; },
  };
  const context = {
    ButtonComponent,
    window: { requestAnimationFrame: () => 0 },
    setTimeout: () => 0,
    clearTimeout: () => {},
    state: {
      coverLookup: {
        tasks: [],
        drawerOpen: true,
        drawerScrollTop: 120,
        modal: { pastedImages: [] },
      },
    },
    HTMLButtonElement: TestButton,
    URLSearchParams,
    console,
    showToast: () => {},
    fetch: async (url) => {
      events.push(`request ${url}`);
      return { ok: true, json: async () => ({ ok: true }) };
    },
    document: {
      body: { classList: { add() {} } },
      getElementById: id => ({ 'cover-lookup-modal': overlay, 'cover-lookup-drawer-body': drawerBody }[id] || null),
    },
  };
  vm.createContext(context);
  vm.runInContext(helperSource, context, { filename: helperPath });
  context.renderCoverLookupModal = () => events.push('render');
  context.ensureCoverLookupPolling = () => {};
  context.applyCoverLookupGalleryPayload = () => {};
  context.markCoverLookupAutomaticImprovementSeen = async () => {};

  await context.openCoverLookupModal({ album_artist: 'Artist', name: 'Album' }, { taskId: 'notification-task' });

  assert.equal(events[0], 'request /utilities/cover-lookup/gallery');
  assert.ok(events.indexOf('render') > 0 && events.indexOf('drawer-scroll-restore') > 0, JSON.stringify(events));
});

// Every Cover Look Up card carries this fallback image (hidden until its preview fails), so a first opening
// downloaded and decoded a 1254 px, 2 MB picture before and beside the real card previews.
test('the card fallback image every Cover Look Up card carries is card-sized', () => {
  const match = helperSource.match(/const previewFallbackImageUrl = '\/static\/(images\/[^']+)'/);
  assert.ok(match, 'the card fallback image is named once');
  const file = path.join(__dirname, '..', '..', '..', 'music_app', 'static', match[1]);
  const bytes = fs.readFileSync(file);
  assert.ok(bytes.length <= 64 * 1024, `${match[1]} is ${bytes.length} bytes`);
  // A RIFF/WEBP VP8X header stores width-1 and height-1 as 24-bit little-endian values at bytes 24 and 27.
  assert.equal(bytes.toString('ascii', 0, 4), 'RIFF');
  assert.equal(bytes.toString('ascii', 8, 16), 'WEBPVP8X');
  const width = 1 + bytes.readUIntLE(24, 3);
  const height = 1 + bytes.readUIntLE(27, 3);
  assert.ok(width <= 480 && height <= 480, `${width}x${height}`);
});

// Owner (round 13, COVER-LOOKUP-FIRST-OPEN): a notification card waited 1-2 s for Cover Look Up while the same
// album opened at once from Album Details: the lookup stayed invisible until its gallery answered (or 1.2 s).
test('a notification opening shows Cover Look Up at once, before its gallery answers', async () => {
  class TestButton {}
  const attributes = new Set();
  const overlay = {
    hidden: true,
    classList: { toggle() {} },
    toggleAttribute(name, force) { if (force) attributes.add(name); else attributes.delete(name); },
    removeAttribute(name) { attributes.delete(name); },
  };
  let answerGallery;
  const context = {
    ButtonComponent,
    window: {},
    setTimeout: () => 0,
    clearTimeout: () => {},
    state: {
      coverLookup: {
        tasks: [{ id: 'notification-task', album_payload: { album_artist: 'Artist', name: 'Album' } }],
        modal: { pastedImages: [] },
      },
    },
    HTMLButtonElement: TestButton,
    URLSearchParams,
    console: { ...console, log() {} },
    showToast: () => {},
    fetch: () => new Promise((resolve) => { answerGallery = resolve; }),
    document: {
      body: { classList: { add() {} } },
      getElementById: id => (id === 'cover-lookup-modal' ? overlay : null),
    },
  };
  vm.createContext(context);
  vm.runInContext(helperSource, context, { filename: helperPath });
  context.renderCoverLookupModal = () => {};
  context.ensureCoverLookupPolling = () => {};
  context.applyCoverLookupGalleryPayload = () => {};
  context.loadCoverLookupPastedImages = () => {};
  context.markCoverLookupAutomaticImprovementSeen = async () => {};
  const shown = [];

  const opening = context.openCoverLookupModal(
    { album_artist: 'Artist', name: 'Album' },
    { taskId: 'notification-task', mobileSheet: true, onVisible: () => shown.push(overlay.hidden) },
  );
  await new Promise((resolve) => setImmediate(resolve));

  assert.ok(answerGallery, 'the gallery request is pending');
  assert.equal(overlay.hidden, false);
  assert.equal(attributes.size, 0, `the lookup is visible, not held back: ${[...attributes]}`);
  assert.deepEqual(shown, [false], 'the opener hears once that the lookup is on screen');
  answerGallery({ ok: true, json: async () => ({ ok: true }) });
  await opening;
  assert.deepEqual(shown, [false]);
});

// Owner (round 13): only a card that may open the release chooser (its tracks now belong to two or more
// albums) waits for the gallery answer, without a timeout, so the lookup never flashes before the chooser.
for (const answer of ['same-album', 'split', 'split-after-an-earlier-opening']) {
  test(`a possible-split notification stays invisible until its gallery answers (${answer})`, async () => {
    class TestButton {}
    const attributes = new Set();
    const overlay = {
      hidden: true,
      classList: { toggle() {}, contains: () => false },
      toggleAttribute(name, force) { if (force) attributes.add(name); else attributes.delete(name); },
      removeAttribute(name) { attributes.delete(name); },
      hasAttribute(name) { return attributes.has(name); },
      setAttribute() {},
    };
    const album = { album_artist: 'ДДТ', name: 'Ремиксы', tracks: [{ path: 'N:/DDT/01.flac' }, { path: 'N:/DDT/02.flac' }] };
    let answerGallery;
    const timers = [];
    const context = {
      ButtonComponent,
      window: {},
      setTimeout: (callback, ms) => { timers.push(ms); return timers.length; },
      clearTimeout: () => {},
      state: {
        coverLookup: {
          tasks: [{ id: 'split-card', possible_split: true, album_payload: album }],
          modal: { pastedImages: [] },
        },
      },
      HTMLButtonElement: TestButton,
      URLSearchParams,
      console: { ...console, log() {} },
      showToast: () => {},
      getAlbumTrackPaths: value => new Set((value?.tracks || []).map(track => track.path)),
      fetch: () => new Promise((resolve) => { answerGallery = resolve; }),
      document: {
        body: { classList: { add() {}, remove() {} } },
        getElementById: id => (id === 'cover-lookup-modal' ? overlay : null),
      },
    };
    vm.createContext(context);
    vm.runInContext(helperSource, context, { filename: helperPath });
    context.renderCoverLookupModal = () => {};
    context.ensureCoverLookupPolling = () => {};
    context.applyCoverLookupGalleryPayload = () => {};
    context.loadCoverLookupPastedImages = () => {};
    context.markCoverLookupAutomaticImprovementSeen = async () => {};
    const choosers = [];
    context.presentCoverLookupSplitChoice = async (releases) => { choosers.push(releases.length); };
    context.closeCoverLookupModal = () => { overlay.hidden = true; };
    const shown = [];
    // FTC-COVERS-046: the lookup was opened before the album was split, so its gallery is cached.
    if (answer === 'split-after-an-earlier-opening') {
      context.cacheCoverLookupGalleryPayload(album, { ok: true, local_covers: [{ candidate_cover_ref: 'N:/DDT/cover.jpg' }] });
    }

    const opening = context.openCoverLookupModal(album, {
      taskId: 'split-card', mobileSheet: true, onVisible: () => shown.push(attributes.has('data-awaiting-identity')),
    });
    await new Promise((resolve) => setImmediate(resolve));
    assert.ok(attributes.has('data-awaiting-identity'), 'the possible split waits for its gallery answer');
    assert.deepEqual(shown, []);
    assert.deepEqual(timers.filter(ms => ms >= 1000), [], 'no fallback timer shows the lookup before the answer');

    answerGallery(answer !== 'same-album'
      ? { ok: false, json: async () => ({ ok: false, resolution_kind: 'album_split', current_releases: [{ album_id: 1 }, { album_id: 2 }] }) }
      : { ok: true, json: async () => ({ ok: true }) });
    await opening;

    if (answer !== 'same-album') {
      assert.deepEqual(choosers, [2], 'the split goes straight to the release chooser');
      assert.equal(overlay.hidden, true, 'the lookup was never shown');
      assert.deepEqual(shown, []);
    } else {
      assert.equal(attributes.has('data-awaiting-identity'), false);
      assert.equal(overlay.hidden, false);
      assert.deepEqual(shown, [false], 'the opener hears once, when the lookup is visible');
    }
  });
}

test('a known split notification goes straight to the release chooser without opening the lookup', async () => {
  class TestButton {}
  const overlay = { hidden: true, classList: { toggle() {} }, toggleAttribute() {}, removeAttribute() {} };
  const album = { album_id: 40, tracks: [{ path: 'N:/A/01.flac' }, { path: 'N:/A/02.flac' }] };
  const context = {
    window: {},
    state: { coverLookup: { tasks: [{ id: 'known-split', album_payload: album }], modal: { pastedImages: [] } } },
    HTMLButtonElement: TestButton,
    URLSearchParams,
    console,
    getAlbumTrackPaths: value => new Set((value?.tracks || []).map(track => track.path)),
    fetch: () => { throw new Error('a known split asks for no gallery'); },
    document: { body: { classList: { add() {} } }, getElementById: id => (id === 'cover-lookup-modal' ? overlay : null) },
  };
  vm.createContext(context);
  vm.runInContext(helperSource, context, { filename: helperPath });
  const choosers = [];
  context.presentCoverLookupSplitChoice = async (releases) => { choosers.push(releases.length); };
  context.recordCoverLookupOptimisticSplit(album, [
    { key: 'a::one', tracks: [{ path: 'N:/A/01.flac' }] },
    { key: 'a::two', tracks: [{ path: 'N:/A/02.flac' }] },
  ]);
  const shown = [];

  await context.openCoverLookupModal(album, { taskId: 'known-split', onVisible: () => shown.push(true) });

  assert.deepEqual(choosers, [2]);
  assert.equal(overlay.hidden, true);
  assert.deepEqual(shown, []);
});

// sandbox2 (2026-11-28): Album Details of an album whose stored candidate snapshot still read "running" from
// a search that ended days earlier asked for /utilities/cover-lookup/tasks every 100 ms while Cover Look Up
// stayed open. Only a running lookup task earns the fast poll; otherwise the drawer's cadence (2.5 s), and
// nothing once Cover Look Up and the drawer are closed and no lookup runs.
function loadCoverLookupPollingHarness({ tasks = [], snapshotStatus = '', activeCount = 0 } = {}) {
  const overlay = { hidden: false };
  const intervals = [];
  const context = {
    window: {
      setInterval: (callback, ms) => { intervals.push({ callback, ms, cleared: false }); return intervals.length; },
      clearInterval: (id) => { if (intervals[id - 1]) intervals[id - 1].cleared = true; },
    },
    state: {
      coverLookup: {
        tasks,
        drawerOpen: false,
        pollingTimer: 0,
        notificationCounts: { active_count: activeCount },
        modal: { taskId: '', candidateSnapshot: snapshotStatus ? { status: snapshotStatus } : null, pastedImages: [] },
      },
    },
    URLSearchParams,
    console,
    document: { getElementById: id => (id === 'cover-lookup-modal' ? overlay : null) },
  };
  vm.createContext(context);
  vm.runInContext(helperSource, context, { filename: helperPath });
  const polls = [];
  context.loadCoverLookupTasksForPolling = async () => { polls.push(polls.length); };
  const galleryRefreshes = [];
  context.refreshCoverLookupGallery = async () => { galleryRefreshes.push(galleryRefreshes.length); };
  const tick = async (count) => {
    for (let index = 0; index < count; index += 1) {
      const live = intervals.filter(interval => !interval.cleared);
      for (const interval of live) await interval.callback();
    }
  };
  return { context, overlay, intervals, polls, galleryRefreshes, tick };
}

test('a stale running snapshot with no running lookup polls at the drawer cadence, then stops when closed', async () => {
  const harness = loadCoverLookupPollingHarness({ snapshotStatus: 'running' });
  harness.context.ensureCoverLookupPolling();
  await harness.tick(1);
  assert.equal(harness.galleryRefreshes.length, 1, 'the stalled snapshot is refreshed on the first tick, not after 2.5 s');
  await harness.tick(49); // 5 s of 100 ms ticks with Cover Look Up open
  assert.equal(harness.galleryRefreshes.length, 1, 'once per distinct snapshot');

  assert.equal(harness.polls.length, 2, `${harness.polls.length} task polls in 5 s; the drawer cadence is one per 2.5 s`);

  harness.overlay.hidden = true;
  harness.context.stopCoverLookupPollingIfIdle();
  await harness.tick(50);
  assert.equal(harness.polls.length, 2, 'nothing polls once Cover Look Up and the drawer are closed');
  assert.equal(harness.intervals.filter(interval => !interval.cleared).length, 0);
});

test('a running lookup task keeps the fast poll while Cover Look Up is open and stops when it ends and closes', async () => {
  const task = { id: 'running-task', status: 'running' };
  const harness = loadCoverLookupPollingHarness({ tasks: [task], snapshotStatus: 'running', activeCount: 1 });
  harness.context.ensureCoverLookupPolling();
  await harness.tick(10);
  assert.equal(harness.polls.length, 10, 'running work is polled every 100 ms');

  task.status = 'completed';
  harness.context.state.coverLookup.notificationCounts.active_count = 0;
  harness.context.state.coverLookup.modal.candidateSnapshot = { status: 'completed' };
  harness.overlay.hidden = true;
  harness.context.stopCoverLookupPollingIfIdle();
  await harness.tick(50);
  assert.equal(harness.polls.length, 10);
  assert.equal(harness.intervals.filter(interval => !interval.cleared).length, 0);
});

// FTC-COVERS-019 (hosted run 46228813754): after Save on a downloadable provider, the optimistic LOCAL card showed the
// provider's own image URL, so the page fetched a third-party host. It shows the same proxied preview as the card.
test('the optimistic local card of a remote save shows the proxied preview, never the provider URL', () => {
  const context = {
    window: {},
    state: { coverLookup: { tasks: [], modal: { pastedImages: [] }, galleryCache: {} } },
    URLSearchParams,
    console,
    getAlbumPathSignature: () => 'album-signature',
    document: { getElementById: () => null },
  };
  vm.createContext(context);
  vm.runInContext(helperSource, context, { filename: helperPath });
  const album = { key: 'artist::album', name: 'Album', album_artist: 'Artist', tracks: [{ path: 'N:/A/01.flac' }] };
  const providerUrl = 'http://cover-fixture.example:4413/apple/artwork/cover/100x100bb.jpg?provider=apple';

  context.cacheOptimisticRemoteCoverGallery(
    album, { id: 'apple-1', source: 'apple', thumbnail_url: providerUrl, url: providerUrl }, 'cover-ref-1', 'task-1',
  );
  const card = context.cachedCoverLookupGalleryPayload(album).local_covers[0];

  assert.equal(card.candidate_cover_ref, 'cover-ref-1');
  assert.match(card.preview_url, /^\/utilities\/cover-lookup\/remote-image\?/);
  assert.equal(new URLSearchParams(card.preview_url.split('?')[1]).get('url'), providerUrl);
});

test('the split chooser lists releases in the gallery order: artist, then year, then album name', async () => {
  // Owner (2026-12-11, Sandbox1): Ремиксы2 was listed above Ремиксы; the chooser follows what the gallery shows.
  const galleryOrderPath = path.join(path.dirname(helperPath), 'utility-list-builders.js');
  const context = {
    window: {},
    state: { coverLookup: { tasks: [], modal: { pastedImages: [] } }, view: {} },
    URLSearchParams,
    console,
    document: { body: { classList: { add() {} } }, getElementById: () => null },
  };
  vm.createContext(context);
  for (const file of [path.join(path.dirname(helperPath), 'gallery-album-types.js'), galleryOrderPath]) {
    vm.runInContext(fs.readFileSync(file, 'utf8'), context, { filename: file });
  }
  vm.runInContext(helperSource, context, { filename: helperPath });
  let listed = null;
  context.buildCoverLookupSplitReleaseItemsHtml = (releases) => {
    listed = releases.map((release) => `${release.album_artist} ${release.year} ${release.name}`);
    return '';
  };
  context.showAppFormDialog = async () => '';
  const release = (album_id, album_artist, year, name) => ({ album_id, album_artist, year, name, track_count: 1 });

  await context.presentCoverLookupSplitChoice([
    release(4, 'ДДТ', 2000, 'Ремиксы2'),
    release(3, 'ДДТ', 2001, 'Ремиксы'),
    release(2, 'ДДТ', 2000, 'Ремиксы'),
    release(1, 'Аквариум', 2005, 'Ремиксы'),
  ]);

  assert.deepEqual([...listed], ['Аквариум 2005 Ремиксы', 'ДДТ 2000 Ремиксы', 'ДДТ 2000 Ремиксы2', 'ДДТ 2001 Ремиксы']);
});

test('the shared current-release chooser lists the albums with its own text and resolves to the chosen one', async () => {
  const releases = [
    { album_id: 31, key: 'a::one', name: 'One', album_artist: 'A', year: 2001, track_count: 1 },
    { album_id: 32, key: 'a::two', name: 'Two', album_artist: 'A', year: 2001, track_count: 2 },
  ];
  const dialogs = [];
  const context = { window: {}, state: { coverLookup: { tasks: [], modal: {} } }, console, URLSearchParams,
    document: { body: { classList: { add: () => {} } }, getElementById: () => null } };
  context.NavigationTree = {
    renderItem: (item) => `<button ${Object.keys(item.attributes)[0]}="${Object.values(item.attributes)[0]}">${item.label}</button>`,
    setItemSelected: () => {},
  };
  context.window.NavigationTree = context.NavigationTree;
  context.buildUtilityAlbumArtbox = () => '';
  context.showAppFormDialog = async (options) => { dialogs.push(options); return '32'; };
  vm.createContext(context);
  vm.runInContext(helperSource, context, { filename: helperPath });

  const chosen = await context.chooseCurrentAlbumRelease(releases, {
    title: 'Album regrouped', message: 'Pick one.', submitLabel: 'Open album', ariaLabel: 'Current releases',
  });

  assert.equal(chosen.album_id, 32);
  assert.equal(dialogs[0].title, 'Album regrouped');
  assert.equal(dialogs[0].submitLabel, 'Open album');
  assert.equal(dialogs[0].submitEnabled, false);
  assert.match(dialogs[0].contentHtml, /^<p class="confirm-modal-text">Pick one\.<\/p><nav class="navigation-tree navigation-tree--choice" aria-label="Current releases"><button data-album-release-choice="31">One<\/button><button data-album-release-choice="32">Two<\/button><\/nav>$/);
  context.showAppFormDialog = async () => null;
  assert.equal(await context.chooseCurrentAlbumRelease(releases, { title: 't', message: 'm' }), null);
});
