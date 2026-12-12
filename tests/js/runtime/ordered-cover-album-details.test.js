const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const sourcePath = path.join(
  __dirname,
  '../../../music_app/static/js/runtime/tag-editor-and-optimistic-updates.js',
);

function loadRuntime() {
  const album = {
    key: 'album-1',
    selected_covers_loaded: true,
    selected_covers: [
      { selection_id: 'front', image_url: '/cover?selection_id=front' },
      { selection_id: 'back', image_url: '/cover?selection_id=back' },
      { selection_id: 'insert', unavailable: true },
    ],
  };
  const context = {
    Intl,
    state: { ui: {}, modalReleases: [album], modalReleaseIndex: 0 },
    console,
  };
  vm.createContext(context);
  vm.runInContext(fs.readFileSync(sourcePath, 'utf8'), context, { filename: sourcePath });
  const renders = [];
  context.getCurrentTrackModalAlbum = () => album;
  context.getTrackModalAlbumRequestKey = (value) => value?.key || '';
  context.resolveAlbumDetailsCoverSlots = (value) => value.selected_covers.map((slot) => ({
    selectionId: slot.selection_id,
    imageUrl: slot.image_url || '',
    unavailable: slot.unavailable === true || !slot.image_url,
  }));
  context.renderTrackModalRelease = (value, options) => renders.push([value.key, options]);
  context.syncMobileAlbumComposition = () => {};
  return { album, context, renders };
}

test('Album Details cover browsing wraps without changing saved order', () => {
  const { album, context, renders } = loadRuntime();
  const savedOrder = album.selected_covers.map((slot) => slot.selection_id);

  assert.equal(context.browseTrackModalSelectedCover(1), true);
  assert.equal(context.getTrackModalSelectedCoverIndex(album), 1);
  assert.equal(context.browseTrackModalSelectedCover(-1), true);
  assert.equal(context.getTrackModalSelectedCoverIndex(album), 0);
  assert.equal(context.browseTrackModalSelectedCover(-1), true);
  assert.equal(context.getTrackModalSelectedCoverIndex(album), 2);
  assert.deepEqual(album.selected_covers.map((slot) => slot.selection_id), savedOrder);
  assert.deepEqual(JSON.parse(JSON.stringify(renders)), [
    ['album-1', { coverOnly: true, coverShuffle: 1 }],
    ['album-1', { coverOnly: true, coverShuffle: -1 }],
    ['album-1', { coverOnly: true, coverShuffle: -1 }],
  ]);
});

// Owner 2026-12-11: the second artbox shows up to three covers in the same stack and browses only its own.
test('the second artbox browses its own covers and leaves the album cover where it is', () => {
  const { album, context, renders } = loadRuntime();
  context.secondArtboxCoverSlots = () => ['a', 'b', 'c'].map((id) => ({ selectionId: id, imageUrl: `/art/${id}` }));
  assert.equal(context.browseTrackModalSelectedCover(1), true);
  assert.equal(context.browseTrackModalSelectedCover(-1, { artbox: 1 }), true);
  assert.equal(context.getTrackModalSelectedCoverIndex(album, 1), 2);
  assert.equal(context.getTrackModalSelectedCoverIndex(album), 1, 'the album cover keeps its browsed cover');
  assert.equal(context.browseTrackModalSelectedCover(0, { absolute: true, artbox: 1 }), true);
  assert.equal(context.getTrackModalSelectedCoverIndex(album, 1), 0);
  assert.equal(context.getTrackModalSelectedCoverIndex(album), 1);
  assert.deepEqual(JSON.parse(JSON.stringify(renders)), [
    ['album-1', { coverOnly: true, coverShuffle: 1 }],
    ['album-1', { coverOnly: true, coverShuffle: -1, coverArtbox: 1 }],
    ['album-1', { coverOnly: true, coverShuffle: 'rear', coverArtbox: 1 }],
  ]);
  // One cover in the second artbox has nothing to browse.
  context.secondArtboxCoverSlots = () => [{ selectionId: 'a', imageUrl: '/art/a' }];
  assert.equal(context.browseTrackModalSelectedCover(1, { artbox: 1 }), false);
});

test('rear-cover activation selects its exact saved slot and different albums default to primary', () => {
  const { album, context } = loadRuntime();

  assert.equal(context.browseTrackModalSelectedCover(1, { absolute: true }), true);
  assert.equal(context.getTrackModalSelectedCoverIndex(album), 1);
  assert.equal(context.getTrackModalSelectedCoverIndex({ ...album, key: 'album-2' }), 0);
});

test('an available rear cover remains selectable when the active saved slot is unavailable', () => {
  const { album, context } = loadRuntime();
  album.selected_covers = [
    { selection_id: 'missing', unavailable: true },
    { selection_id: 'front', image_url: '/cover?selection_id=front' },
  ];

  assert.equal(context.browseTrackModalSelectedCover(1, { absolute: true }), true);
  assert.equal(context.getTrackModalSelectedCoverIndex(album), 1);
});

test('a downloaded local cover shows its provider badge unless the album page setting is off', () => {
  // Owner 2026-11-17: album page setting "Display provider badge for local covers".
  const { context } = loadRuntime();
  let setting = null;
  context.document = { documentElement: { getAttribute: name => (name === 'data-library-source-local-cover-badges' ? setting : null) } };
  context.buildTrackModalCoverSourceBadge = source => `<badge>${source}</badge>`;

  assert.equal(context.buildAlbumDetailsLocalCoverSourceBadge({ kind: 'local', source: 'discogs' }), '<badge>discogs</badge>');
  setting = 'true';
  assert.equal(context.buildAlbumDetailsLocalCoverSourceBadge({ kind: 'local', source: 'discogs' }), '<badge>discogs</badge>');
  assert.equal(context.buildAlbumDetailsLocalCoverSourceBadge({ kind: 'local' }), '', 'an own file has no provider');
  assert.equal(context.buildAlbumDetailsLocalCoverSourceBadge({ kind: 'remote', source: 'spotify' }), '');
  setting = 'false';
  assert.equal(context.buildAlbumDetailsLocalCoverSourceBadge({ kind: 'local', source: 'discogs' }), '');
});

// FTC-COVERS-040: Album Details names its cover by the address it built on every path. The preview loader records
// the absolute URL, so a cover restored after a failed save read differently from the one shown before it.
test('a loaded Album Details cover keeps the address Album Details built', async () => {
  const { context } = loadRuntime();
  const image = {
    attributes: {},
    setAttribute(name, value) { this.attributes[name] = value; },
  };
  context.loadGalleryCoverPreviewImage = async (element) => {
    element.setAttribute('data-production-cover-src', 'http://127.0.0.1:5300/cover/ref?size=480&v=1');
    return { productionUrl: 'http://127.0.0.1:5300/cover/ref?size=480&v=1', displayUrl: 'blob:x' };
  };
  context.loadTrackModalCoverImage(image, '/cover/ref?size=480&v=1', () => true);
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(image.attributes['data-production-cover-src'], '/cover/ref?size=480&v=1');
});

// FTC-COVERS-040 (CI 47661614163): the off-page swap that restores the prior cover after a failed save loads through
// the same preview loader, so it too names the address Album Details built.
test('a cover swapped in after its off-page load keeps the address Album Details built', async () => {
  const { context } = loadRuntime();
  const image = {
    attributes: {}, complete: true, naturalWidth: 480,
    setAttribute(name, value) { this.attributes[name] = value; },
    closest: () => visual,
  };
  const visual = {};
  const replaced = [];
  context.URL = URL;
  context.window = { location: { href: 'http://127.0.0.1:5300/albums' } };
  context.document = {
    images: [],
    createElement: () => ({ set innerHTML(_html) {}, querySelector: () => image }),
  };
  context.handleTrackModalCoverImageLoad = () => {};
  context.loadGalleryCoverPreviewImage = async (element) => {
    element.setAttribute('data-production-cover-src', 'http://127.0.0.1:5300/cover/ref?size=480&v=1');
    return { productionUrl: 'http://127.0.0.1:5300/cover/ref?size=480&v=1', displayUrl: 'blob:x' };
  };
  const shown = { closest: () => ({ replaceWith: (next) => replaced.push(next) }) };
  await context.replaceTrackModalCoverWhenDecoded(shown, '/cover/ref?size=480&v=1', '<img>', () => true, () => true);
  assert.deepEqual(replaced, [visual]);
  assert.equal(image.attributes['data-production-cover-src'], '/cover/ref?size=480&v=1');
});
