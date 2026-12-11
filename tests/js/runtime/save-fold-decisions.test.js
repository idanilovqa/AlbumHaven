const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const modulePath = path.join(__dirname, '../../../music_app/static/js/runtime/save-fold-decisions.js');
const source = fs.readFileSync(modulePath, 'utf8');

const card = (name, paths) => ({
  key: `artist::${name.toLowerCase()}`, name, album_artist: 'Artist', track_paths: paths, tracks: [],
});
const album = (name, paths) => ({ ...card(name, paths), tracks: paths.map((trackPath) => ({ path: trackPath })) });

function page({ cards, revision = 7, stored = [], overrides = {} }) {
  const storage = new Map([['albumHaven.savingTagEdits', JSON.stringify(stored)]]);
  const applied = [];
  const context = {
    console, setTimeout, clearTimeout,
    state: { status: { inventory_mutation_revision: revision }, view: {} },
    getLocalStorageItem: (key, fallback) => storage.get(key) ?? fallback,
    setLocalStorageItem: (key, value) => storage.set(key, value),
    fetch: () => Promise.resolve({ ok: true, json: async () => ({ ok: true, albums: [] }) }),
    collectVisibleAlbumsUnique: () => cards,
    getAlbumTrackPaths: (value) => new Set([
      ...(value?.track_paths || []), ...(value?.tracks || []).map((track) => track.path),
    ]),
    buildOptimisticUpdatedAlbumsFromEdits: () => [{ name: 'edited' }],
    applyUpdatedAlbumsToCurrentView: (albums, options) => applied.push(options.tagEdits),
    mergeViewPayload() {}, synchronizeCurrentViewAlbumIndex() {}, showRepairAlert() {}, showToast() {}, renderView() {},
    ...overrides,
  };
  vm.createContext(context);
  vm.runInContext(`${source}\nglobalThis.saveFolds = saveFoldDecisions;`, context, { filename: modulePath });
  const start = (original, updates) => context.saveFolds.start({
    album: original, updates, stillOwns: () => true, render() {},
  });
  return { applied, start, storage, show: () => context.saveFolds.show(), state: context.state, context };
}

test('FTC-TAGS-038 a finished save keeps its fold over a view the library has not folded yet', async () => {
  // The save's completion refresh can read the copy as its own card before the library folds the pair;
  // the fold the save showed must not go back for that frame, until a view holds the fold itself.
  const twin = card('Twin', ['t1']);
  const copy = card('Copy', ['c1']);
  const decision = { ok: true, albums: [{
    album_key: copy.key, track_paths: ['c1'], folds_into_key: twin.key, folds_into: ['t1'],
  }] };
  const view = page({ cards: [], overrides: {
    fetch: () => Promise.resolve({ ok: true, json: async () => decision }),
  } });
  const groups = () => [{ artist: 'Artist', albums: [twin, copy] }];
  view.state.view = { artist_groups: groups() };
  view.context.mergeViewPayload = (patch) => Object.assign(view.state.view, patch);
  const save = view.start(album('Copy', ['c1']), { c1: { album: 'Twin' } });
  save.follow();
  await new Promise((resolve) => setImmediate(resolve));
  const shownAlbums = () => view.state.view.artist_groups.flatMap((group) => group.albums.map((item) => item.name));
  assert.deepEqual(shownAlbums(), ['Twin']);

  save.finish();
  view.state.view = { artist_groups: groups() };
  view.show();
  assert.deepEqual(shownAlbums(), ['Twin'], 'the completion refresh does not bring the folded copy back');
  assert.equal(JSON.parse(view.storage.get('albumHaven.savingTagEdits')).length, 0, 'nothing is left stored');

  view.state.view = { artist_groups: [{ artist: 'Artist', albums: [twin] }] };
  view.show();
  view.state.view = { artist_groups: groups() };
  view.show();
  assert.deepEqual(shownAlbums(), ['Twin', 'Copy'], 'once a view holds the fold, the library owns it again');
});

test('FTC-TAGS-015 a render during a partial move does not apply the move again', () => {
  const view = page({ cards: [card('Source', ['2', '3']), card('Destination', ['1'])] });
  view.start(album('Source', ['1', '2', '3']), { 1: { album: 'Destination' } });

  view.show();
  view.show();

  assert.deepEqual(view.applied, []);
});

test('FTC-TAGS-015 a render during a partial move of a card without paths does not apply it again', () => {
  const view = page({ cards: [card('Source', [])] });
  view.start(album('Source', ['1', '2']), { 1: { album: 'Destination' } });

  view.show();

  assert.deepEqual(view.applied, []);
});

test('a view read during a save still shows a partial move whose track is back in its source', () => {
  const view = page({ cards: [card('Source', ['1', '2'])] });
  view.start(album('Source', ['1', '2']), { 1: { album: 'Destination' } });

  view.show();

  assert.equal(view.applied.length, 1);
});

test('FTC-TAGS-041 a page opened during a whole-album rename shows it', () => {
  const updates = { 1: { album: 'Renamed' }, 2: { album: 'Renamed' } };
  const stored = [{ id: 'other', at: Date.now(), revision: 7, album: album('Original', ['1', '2']), updates }];
  const view = page({ cards: [card('Original', [])], revision: 7, stored });

  view.show();

  assert.equal(view.applied.length, 1);
});

test('FTC-TAGS-008 a save another page left behind is not applied once the library moved past it', () => {
  const updates = { 1: { album: 'Renamed' } };
  const stored = [{ id: 'other', at: Date.now(), revision: 7, album: album('Original', ['1']), updates }];
  const view = page({ cards: [card('Original', ['1'])], revision: 8, stored });

  view.show();

  assert.deepEqual(view.applied, []);
});

test('a save in this page outlasts another save committing before it', () => {
  const view = page({ cards: [card('Original', ['1'])], revision: 7 });
  view.start(album('Original', ['1']), { 1: { album: 'Renamed' } });
  view.state.status.inventory_mutation_revision = 8;

  view.show();

  assert.equal(view.applied.length, 1);
});

// Owner (2026-11-29, "Fold immediately"): FTC-TAGS-039 kept the copy's card after its save completed until the
// duplicate index's background pass (hosted run 46234264853: the completion refresh still listed it).
test('FTC-TAGS-039 a save whose fold decision failed folds its copy at once from its committed folds', async () => {
  const twin = card('Twin', ['t1']);
  const copy = card('Copy', ['c1']);
  const view = page({ cards: [], overrides: {
    fetch: () => Promise.resolve({ ok: false, json: async () => ({ ok: false, code: 'timed_out' }) }),
  } });
  const groups = () => [{ artist: 'Artist', albums: [twin, copy] }];
  view.state.view = { artist_groups: groups() };
  view.context.mergeViewPayload = (patch) => Object.assign(view.state.view, patch);
  const shownAlbums = () => view.state.view.artist_groups.flatMap((group) => group.albums.map((item) => item.name));
  const save = view.start(album('Copy', ['c1']), { c1: { album: 'Twin Copy' } });
  save.follow();
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(shownAlbums(), ['Twin', 'Copy'], 'a failed decision keeps the copy while the save runs');

  const folded = save.finish({ albums: [{
    album_key: copy.key, track_paths: ['c1'], folds_into_key: twin.key, folds_into: ['t1'],
  }] });

  assert.equal(folded, true);
  assert.deepEqual(shownAlbums(), ['Twin'], 'the copy folds into its original at once');
  // The save's own render of the folded view (hosted run 46234982074) must not read as the library's fold.
  view.show();
  view.state.view = { artist_groups: groups() };
  view.show();
  assert.deepEqual(shownAlbums(), ['Twin'], 'the completion refresh does not bring the folded copy back');
});

// FTC-TAGS-031P (owner, 2026-12-11): a refused check replaced the running save's message, whose result the
// owner then never saw. The warning is its own notice; the save's alert keeps its progress.
test('FTC-TAGS-031P a refused fold check leaves the save\'s progress message and warns on its own', async () => {
  const running = 'Updating 5 tracks in “Ремиксы”.';
  let saveAlert = running;
  const toasts = [];
  const view = page({ cards: [], overrides: {
    fetch: () => Promise.resolve({ ok: false, json: async () => ({ ok: false, code: 'outdated' }) }),
    showRepairAlert: (message) => { saveAlert = message; },
    showToast: (message, variant) => toasts.push([message, variant]),
  } });
  view.state.view = { artist_groups: [{ artist: 'Artist', albums: [card('Copy', ['c1'])] }] };
  const save = view.start(album('Copy', ['c1']), { c1: { album: 'Ремиксы' } });
  save.follow();
  await new Promise((resolve) => setImmediate(resolve));

  assert.equal(saveAlert, running, 'the save keeps its progress message');
  assert.deepEqual(toasts, [['The fold couldn’t be checked, so that copy keeps its card for now.', 'warning']]);
});

test('a save with a decision keeps it over committed folds', async () => {
  const twin = card('Twin', ['t1']);
  const copy = card('Copy', ['c1']);
  const decided = { ok: true, albums: [] };
  const view = page({ cards: [], overrides: {
    fetch: () => Promise.resolve({ ok: true, json: async () => decided }),
  } });
  view.state.view = { artist_groups: [{ artist: 'Artist', albums: [twin, copy] }] };
  view.context.mergeViewPayload = (patch) => Object.assign(view.state.view, patch);
  const save = view.start(album('Copy', ['c1']), { c1: { album: 'Copy' } });
  save.follow();
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(save.finish({ albums: [{
    album_key: copy.key, track_paths: ['c1'], folds_into_key: twin.key, folds_into: ['t1'],
  }] }), false);
  assert.deepEqual(view.state.view.artist_groups[0].albums.map((item) => item.name), ['Twin', 'Copy']);
});

const countingPaths = (counter) => (value) => {
  counter.reads += 1;
  return new Set([...(value?.track_paths || []), ...(value?.tracks || []).map((track) => track.path)]);
};

// Review fix (release 0.12.0): the saves are laid over each view once, not on every render of it.
test('renders of a view the saves were already laid over do not scan its cards again', () => {
  const counter = { reads: 0 };
  const view = page({ cards: [card('Source', ['1', '2'])], overrides: { getAlbumTrackPaths: countingPaths(counter) } });
  view.start(album('Source', ['1', '2']), { 1: { album: 'Destination' } });
  view.show();
  const laid = counter.reads;
  assert.ok(laid > 0);
  view.show();
  view.show();
  assert.equal(counter.reads, laid, 'the same view is not scanned again');
  assert.equal(view.applied.length, 1);

  view.state.view = {};
  view.show();
  assert.ok(counter.reads > laid, 'a newly applied view is checked');
});

test("a finished save's fold is not re-checked on every render of the same view", async () => {
  const counter = { reads: 0 };
  const twin = card('Twin', ['t1']);
  const copy = card('Copy', ['c1']);
  const decision = { ok: true, albums: [{
    album_key: copy.key, track_paths: ['c1'], folds_into_key: twin.key, folds_into: ['t1'],
  }] };
  const view = page({ cards: [], overrides: {
    fetch: () => Promise.resolve({ ok: true, json: async () => decision }),
    getAlbumTrackPaths: countingPaths(counter),
    collectVisibleAlbumsUnique: () => { counter.reads += 1; return []; },
  } });
  view.state.view = { artist_groups: [{ artist: 'Artist', albums: [twin, copy] }] };
  view.context.mergeViewPayload = (patch) => { view.state.view = { ...view.state.view, ...patch }; };
  const save = view.start(album('Copy', ['c1']), { c1: { album: 'Twin' } });
  save.follow();
  await new Promise((resolve) => setImmediate(resolve));
  save.finish();
  view.state.view = { artist_groups: [{ artist: 'Artist', albums: [twin, copy] }] };
  view.show();
  const settled = counter.reads;
  for (let render = 0; render < 5; render += 1) view.show();
  assert.equal(counter.reads, settled, 'settling renders do not scan the cards');

  view.state.view = { artist_groups: [{ artist: 'Artist', albums: [twin] }] };
  view.show();
  const cleared = counter.reads;
  view.state.view = { artist_groups: [{ artist: 'Artist', albums: [twin, copy] }] };
  view.show();
  assert.equal(counter.reads, cleared, 'once a view without the copy was applied, nothing is left settling');
});

test('a failed save can be ended by its fail handle alone', () => {
  const view = page({ cards: [card('Original', ['1'])] });
  const { fail } = view.start(album('Original', ['1']), { 1: { album: 'Renamed' } });
  fail();
  assert.equal(JSON.parse(view.storage.get('albumHaven.savingTagEdits')).length, 0);
});

// Owner (2026-12-04): the device keeps at most 200 saves in progress; past it the oldest goes first.
test('the device keeps the 200 newest saves in progress, the oldest going first', () => {
  const now = Date.now();
  const stored = Array.from({ length: 200 }, (_, index) => ({
    id: `kept-${index}`, at: now - 60_000 + index, album: album(`Album ${index}`, [`p${index}`]), updates: {},
  }));
  const view = page({ cards: [], stored });
  view.start(album('Newest', ['new']), { new: { album: 'Newest' } });
  const kept = JSON.parse(view.storage.get('albumHaven.savingTagEdits'));
  assert.equal(kept.length, 200);
  assert.equal(kept.some((save) => save.id === 'kept-0'), false, 'the oldest save went');
  assert.ok(kept.some((save) => save.id === 'kept-1'));
  assert.ok(kept.some((save) => save.album.name === 'Newest'));
});
