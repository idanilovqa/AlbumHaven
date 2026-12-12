const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

// Owner 2026-12-11: the albums opened last open again at once from this page's memory, then check themselves once.
const modulePath = path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'js', 'runtime', 'album-details-cache.js');

function loadCache({ answer } = {}) {
  const overlay = { hidden: true };
  const calls = { fetch: [], cached: [], refreshed: [], followed: 0, errors: [] };
  const context = {
    console: { error: (...args) => calls.errors.push(args) },
    Promise,
    state: { status: { inventory_mutation_revision: 1 }, modalReleases: [], modalReleaseIndex: 0 },
    getAlbumRequestKey: (album) => String(album?.key || ''),
    getTrackModalElements: () => ({ overlay }),
    knownInventoryMutationRevision: () => context.state.status.inventory_mutation_revision,
    fetchTrackModalAlbumDetails(albumKey, options) {
      calls.fetch.push({ albumKey, ...options });
      return Promise.resolve().then(() => answer(albumKey, options));
    },
    cacheHydratedTrackModalAlbum(albumKey, album, options) {
      calls.cached.push({ albumKey, album, etag: options?.etag });
    },
    refreshOpenTrackModalVersionState(albumKey, album) {
      calls.refreshed.push({ albumKey, album });
    },
    refreshOpenTrackModalAfterInventoryMutation() {
      calls.followed += 1;
      return Promise.resolve(true);
    },
  };
  vm.createContext(context);
  vm.runInContext(fs.readFileSync(modulePath, 'utf8'), context, { filename: modulePath });
  const show = (album) => {
    overlay.hidden = false;
    context.state.modalReleases = [album];
  };
  return { context, calls, show, overlay };
}

const album = (number, extra = {}) => ({ key: `album-${number}`, album_id: number, name: `Album ${number}`, tracks: [{ path: `${number}.mp3` }], ...extra });

test('keeps the 20 albums opened last and drops the least recently opened at the 21st', () => {
  const { context } = loadCache();
  const albums = Array.from({ length: 21 }, (_, index) => album(index + 1));
  albums.slice(0, 20).forEach((item) => context.rememberOpenedAlbumDetails(item, `"etag-${item.album_id}"`));
  // Opening the first again makes it the most recently opened.
  assert.equal(context.findOpenedAlbumDetails('album-1', 1), albums[0]);

  context.rememberOpenedAlbumDetails(albums[20], '"etag-21"');

  assert.equal(context.findOpenedAlbumDetails('album-2', 2, { peek: true }), null, 'the 21st open drops the oldest');
  for (const kept of [albums[0], ...albums.slice(2)]) {
    assert.equal(context.findOpenedAlbumDetails(kept.key, kept.album_id, { peek: true }), kept);
  }
});

test('a copy is kept only with the ETag of the answer it shows, and shown again keeps its own', () => {
  const { context } = loadCache();
  const first = album(1);
  context.rememberOpenedAlbumDetails(first, '');
  context.rememberOpenedAlbumDetails({ ...album(2), fromDeviceCopy: true }, '"from-the-device"');
  assert.equal(context.findOpenedAlbumDetails('album-1', 1), null, 'no ETag: never kept');
  assert.equal(context.findOpenedAlbumDetails('album-2', 2), null, 'the device copy is never kept');

  context.rememberOpenedAlbumDetails(first, '"one"');
  context.rememberOpenedAlbumDetails(first);
  assert.equal(context.findOpenedAlbumDetails('album-1', 1), first);
  context.rememberOpenedAlbumDetails(album(1), '');
  assert.equal(context.findOpenedAlbumDetails('album-1', 1), first, 'another object without an ETag never replaces it');
});

test('a copy answers only for its own album id and key', () => {
  const { context } = loadCache();
  const shared = album(1, { key: 'shared' });
  const other = album(2, { key: 'shared' });
  context.rememberOpenedAlbumDetails(shared, '"one"');
  context.rememberOpenedAlbumDetails(other, '"two"');
  assert.equal(context.findOpenedAlbumDetails('shared', 1), shared);
  assert.equal(context.findOpenedAlbumDetails('shared', 2), other, 'another release under the same key');
  assert.equal(context.findOpenedAlbumDetails('shared', 3), null);
  assert.equal(context.findOpenedAlbumDetails('shared'), null, 'a shared key alone names no release');
  // The answer names the album by its reference; the card that opens it, by its key.
  const referenced = album(4, { key: 'card-key', album_ref: 'ref:4' });
  context.rememberOpenedAlbumDetails(referenced, '"four"');
  assert.equal(context.findOpenedAlbumDetails('card-key', 4), referenced);
  assert.equal(context.findOpenedAlbumDetails('ref:4', 4), referenced);
  context.forgetOpenedAlbumDetails(['card-key']);
  assert.equal(context.findOpenedAlbumDetails('ref:4', 4), null);
  const keyOnly = { key: 'no-id', tracks: [] };
  context.rememberOpenedAlbumDetails(keyOnly, '"three"');
  assert.equal(context.findOpenedAlbumDetails('no-id'), keyOnly, 'an album without an id is kept under its key');
});

test('a save drops the copy; a server answer replaces it in place; any other change drops it', () => {
  const { context } = loadCache();
  const [first, second, third] = [album(1), album(2), album(3)];
  [first, second, third].forEach((item, index) => context.rememberOpenedAlbumDetails(item, `"${index}"`));

  context.forgetOpenedAlbumDetails(['album-1', 'an alias it is not known by']);
  assert.equal(context.findOpenedAlbumDetails('album-1', 1, { peek: true }), null);

  const answered = album(2, { name: 'Album 2 renamed' });
  context.updateOpenedAlbumDetails(['album-2'], answered, '"new"');
  assert.equal(context.findOpenedAlbumDetails('album-2', 2, { peek: true }), answered);

  context.updateOpenedAlbumDetails(['album-3'], { ...third, name: 'edited, not saved' }, '');
  assert.equal(context.findOpenedAlbumDetails('album-3', 3, { peek: true }), null);

  context.updateOpenedAlbumDetails(['album-4'], album(4), '"never opened"');
  assert.equal(context.findOpenedAlbumDetails('album-4', 4, { peek: true }), null, 'a load alone never adds a copy');
});

test('an unchanged copy is checked with one conditional request and kept as loaded, the page untouched', async () => {
  const { context, calls, show } = loadCache({ answer: () => ({ notModified: true }) });
  const copy = album(1);
  context.rememberOpenedAlbumDetails(copy, '"one"');
  show(copy);

  await Promise.all([context.checkOpenedAlbumDetails('album-1', copy), context.checkOpenedAlbumDetails('album-1', copy)]);

  assert.deepEqual(calls.fetch, [{ albumKey: 'album-1', albumId: 1, etag: '"one"' }], 'one request, however often it opens');
  assert.deepEqual(calls.cached.map(({ albumKey, album: cached, etag }) => [albumKey, cached === copy, etag]), [['album-1', true, '"one"']]);
  assert.deepEqual(calls.refreshed, []);
  assert.equal(context.findOpenedAlbumDetails('album-1', 1), copy);
});

test('a changed album is shown in place on the open page and kept with its new ETag', async () => {
  const changed = album(1, { name: 'Album 1 retitled' });
  const { context, calls, show } = loadCache({ answer: () => changed });
  context.noteAlbumDetailsAnswerEtag(changed, '"two"');
  const copy = album(1);
  context.rememberOpenedAlbumDetails(copy, '"one"');
  show(copy);

  await context.checkOpenedAlbumDetails('album-1', copy);

  assert.deepEqual(calls.refreshed, [{ albumKey: 'album-1', album: changed }]);
  assert.deepEqual(calls.cached.map(({ album: cached, etag }) => [cached, etag]), [[changed, '"two"']]);
  assert.equal(context.findOpenedAlbumDetails('album-1', 1), changed);
  context.rememberOpenedAlbumDetails(changed);
  assert.equal(context.findOpenedAlbumDetails('album-1', 1), changed, 'it keeps the new ETag');
});

test('an answer to a check that a library change overtook stays a copy, never loaded details', async () => {
  const changed = album(1, { name: 'Album 1 retitled' });
  let revise = null;
  const { context, calls, show } = loadCache({ answer: () => { revise(); return changed; } });
  revise = () => { context.state.status.inventory_mutation_revision = 2; };
  context.noteAlbumDetailsAnswerEtag(changed, '"two"');
  const copy = album(1);
  context.rememberOpenedAlbumDetails(copy, '"one"');
  show(copy);

  await context.checkOpenedAlbumDetails('album-1', copy);

  assert.deepEqual(calls.cached, []);
  assert.deepEqual(calls.refreshed.map(({ album: shown }) => shown), [changed]);
  assert.equal(context.findOpenedAlbumDetails('album-1', 1), changed);
});

test('a closed page only keeps the new details; the device copy and an unreachable server leave the copy shown', async () => {
  for (const answer of [
    () => ({ ...album(1), fromDeviceCopy: true }),
    () => { throw Object.assign(new TypeError('Failed to fetch'), { serverUnreachable: true }); },
    () => { throw Object.assign(new Error('Album detail request failed: 500'), { status: 500 }); },
  ]) {
    const { context, calls, show } = loadCache({ answer });
    const copy = album(1);
    context.rememberOpenedAlbumDetails(copy, '"one"');
    show(copy);
    await context.checkOpenedAlbumDetails('album-1', copy);
    assert.deepEqual([calls.cached, calls.refreshed, calls.followed, calls.errors], [[], [], 0, []]);
    assert.equal(context.findOpenedAlbumDetails('album-1', 1), copy);
  }

  const changed = album(1, { name: 'Album 1 retitled' });
  const { context, calls, overlay } = loadCache({ answer: () => changed });
  const copy = album(1);
  context.rememberOpenedAlbumDetails(copy, '"one"');
  overlay.hidden = true;
  await context.checkOpenedAlbumDetails('album-1', copy);
  assert.deepEqual(calls.refreshed, [], 'nothing is open to update');
  assert.equal(calls.cached.length, 1);
});

test('a split or removed album drops its copy and the open page follows the server like a library change', async () => {
  const { context, calls, show } = loadCache({
    answer: () => { throw Object.assign(new Error('Album not found'), { status: 404 }); },
  });
  const copy = album(1);
  context.rememberOpenedAlbumDetails(copy, '"one"');
  show(copy);

  await context.checkOpenedAlbumDetails('album-1', copy);

  assert.equal(calls.followed, 1, 'refreshOpenTrackModalAfterInventoryMutation follows the lineage');
  assert.deepEqual([calls.cached, calls.refreshed], [[], []]);
  assert.equal(context.findOpenedAlbumDetails('album-1', 1), null);
});

test('an edit waits for a running check, and runs at once when none runs', async () => {
  let release = null;
  const { context, show } = loadCache({ answer: () => new Promise((resolve) => { release = () => resolve({ notModified: true }); }) });
  const order = [];
  assert.equal(context.afterOpenedAlbumDetailsChecked(() => { order.push('at once'); return 'ran'; }), 'ran');

  const copy = album(1);
  context.rememberOpenedAlbumDetails(copy, '"one"');
  show(copy);
  const check = context.checkOpenedAlbumDetails('album-1', copy);
  const edit = context.afterOpenedAlbumDetailsChecked(() => order.push('after the check'));
  await Promise.resolve();
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(order, ['at once']);
  release();
  await check;
  await edit;
  assert.deepEqual(order, ['at once', 'after the check']);
});
