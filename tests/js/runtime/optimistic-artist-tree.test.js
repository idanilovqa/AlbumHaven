const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const modulePath = path.join(__dirname, '../../../music_app/static/js/runtime/optimistic-artist-tree.js');
const source = fs.readFileSync(modulePath, 'utf8');

function tree(sidebar, visible = [], indexed = []) {
  const context = {
    state: { view: { artists_sidebar: sidebar }, gallery: { sidebarArtistsOverride: null }, ui: {} },
    getAlbumTrackPaths: (album) => new Set(album?.track_paths || []),
    findVisibleAlbumByTrackPaths: (paths) => visible.find((card) => card.track_paths.some((path) => paths.has(path))),
    getIndexedAlbum: (key) => indexed.find((album) => album.key === key) || null,
  };
  vm.createContext(context);
  vm.runInContext(source, context, { filename: modulePath });
  return {
    apply: (original, updated, kept = false) => context.applyTagEditToArtistTree(original, updated, kept),
    keeps: (album, updates) => context.artistTreeKeepsEditedAlbum(album, updates),
    list: () => context.state.view.artists_sidebar,
    serverTree: (sidebar) => JSON.parse(JSON.stringify(
      context.withPendingArtistTreeEdits(sidebar).map(({ artist, count }) => [artist, count]))),
    settle: (id, options) => context.settleArtistTreeEdit(id, options),
    // A root tree held a window at a time (0374): ranks [start, start + rows) of `count` artists.
    window: (start, count) => Object.assign(context.state.view, { artists_sidebar_start: start, artist_count: count }),
    state: () => context.state.view,
    serverWindow: (view) => context.applyPendingArtistTreeEditsToView(view),
    // A tree the page shows, read at an inventory revision (refreshArtistTreeAfterInventoryMutation).
    load: (rows, revision) => {
      context.state.view.artists_sidebar = rows.map(([artist, count]) => entry(artist, count));
      context.state.ui.appliedArtistTreeInventoryMutationRevision = revision;
    },
    read: () => JSON.parse(JSON.stringify(context.state.view.artists_sidebar.map(({ artist, count }) => [artist, count]))),
  };
}

const entry = (artist, count) => ({ artist, artist_display: artist, count });

test('FTC-TAGS-040 an album moved to a new artist shows that artist in the tree at Save', () => {
  const view = tree([entry('Alpha', 2), entry('Zulu', 1)]);

  view.apply({ album_artist: 'Alpha' }, [{ album_artist: 'Mike' }]);

  assert.deepEqual(view.read(), [['Alpha', 1], ['Mike', 1], ['Zulu', 1]]);
});

test('an artist whose only album moves leaves the tree, and an existing artist gains it', () => {
  const view = tree([entry('Alpha', 1), entry('Zulu', 1)]);

  view.apply({ album_artist: 'alpha' }, [{ album_artist: 'ZULU' }]);

  assert.deepEqual(view.read(), [['Zulu', 2]]);
});

test('a partial move keeps the source count and adds the destination', () => {
  const view = tree([entry('Alpha', 1)]);

  view.apply({ key: 'a::x', album_artist: 'Alpha' }, [{ key: 'a::x', album_artist: 'Alpha' }, { album_artist: 'Beta' }], true);

  assert.deepEqual(view.read(), [['Alpha', 1], ['Beta', 1]]);
});

test('an edit that keeps the album artist leaves the tree as it was', () => {
  const view = tree([entry('Alpha', 3)]);

  view.apply({ album_artist: 'Alpha' }, [{ album_artist: 'Alpha', name: 'Renamed' }]);

  assert.deepEqual(view.read(), [['Alpha', 3]]);
});

test('FTC-TAGS-040 moving one copy of a twin out keeps the selected artist in the tree', () => {
  // The twin's card lists one copy and carries the marker.
  const twin = { key: 'a::twin', album_artist: 'Alpha', track_paths: ['1', '2'], has_duplicate_files: true };
  const copy = { key: 'a::twin', album_artist: 'Alpha', track_paths: ['1', '2'] };
  const updates = { 1: { album_artist: 'Beta' }, 2: { album_artist: 'Beta' } };
  const view = tree([entry('Alpha', 1)], [twin]);

  const kept = view.keeps(copy, updates);
  view.apply(copy, [{ key: 'b::twin', album_artist: 'Beta' }], kept);

  assert.equal(kept, true);
  assert.deepEqual(view.read(), [['Alpha', 1], ['Beta', 1]]);
});

test('an edit of every file of the card does not keep it', () => {
  const album = { key: 'a::x', album_artist: 'Alpha', track_paths: ['1', '2'] };
  const view = tree([entry('Alpha', 1)], [album]);

  assert.equal(view.keeps(album, { 1: { album: 'Y' }, 2: { album: 'Y' } }), false);
});

test('FTC-TAGS-036 an edit that moves no album between artists keeps the same tree list', () => {
  const sidebar = [entry('Alpha', 2)];
  const view = tree(sidebar);
  const before = view.list();

  view.apply({ key: 'a::x', album_artist: 'Alpha' }, [{ key: 'a::y', album_artist: 'Alpha' }], false);

  assert.equal(view.list(), before);
});

test('FTC-TAGS-040 a tree the server sends while the save is written still shows the move', () => {
  const view = tree([entry('Alpha', 2)]);
  view.apply({ key: 'a::x', album_artist: 'Alpha' }, [{ key: 'm::x', album_artist: 'Mike' }], false);

  assert.deepEqual(view.serverTree([entry('Alpha', 2), entry('Zulu', 1)]), [['Alpha', 1], ['Mike', 1], ['Zulu', 1]]);
});

test('FTC-TAGS-040 a failed save takes its artist back out of the tree', () => {
  const view = tree([entry('Alpha', 2)]);
  const id = view.apply({ key: 'a::x', album_artist: 'Alpha' }, [{ key: 'm::x', album_artist: 'Mike' }], false);

  view.settle(id, { failed: true });

  assert.deepEqual(view.read(), [['Alpha', 2]]);
  assert.deepEqual(view.serverTree([entry('Alpha', 2)]), [['Alpha', 2]]);
});

test('a finished save leaves the trees the server sends afterwards as they are', () => {
  const view = tree([entry('Alpha', 2)]);
  const id = view.apply({ key: 'a::x', album_artist: 'Alpha' }, [{ key: 'm::x', album_artist: 'Mike' }], false);

  view.settle(id);

  assert.deepEqual(view.read(), [['Alpha', 1], ['Mike', 1]]);
  assert.deepEqual(view.serverTree([entry('Alpha', 1), entry('Mike', 1)]), [['Alpha', 1], ['Mike', 1]]);
});

test('FTC-TAGS-052 a tree read after the save committed, before it was acknowledged, counts the save once', () => {
  const view = tree([entry('Alpha', 2)]);
  const id = view.apply({ key: 'a::x', album_artist: 'Alpha' }, [{ key: 'm::x', album_artist: 'Mike' }], false);
  // The status poll saw the commit (revision 8) and read the tree before the save's answer arrived.
  view.load(view.serverTree([entry('Alpha', 1), entry('Mike', 1)]), 8);

  view.settle(id, { committedRevision: 8 });

  assert.deepEqual(view.read(), [['Alpha', 1], ['Mike', 1]]);
});

test('a tree read before the save committed keeps the save at its acknowledgement', () => {
  const view = tree([entry('Alpha', 2)]);
  const id = view.apply({ key: 'a::x', album_artist: 'Alpha' }, [{ key: 'm::x', album_artist: 'Mike' }], false);
  view.load(view.serverTree([entry('Alpha', 2)]), 7);

  view.settle(id, { committedRevision: 8 });

  assert.deepEqual(view.read(), [['Alpha', 1], ['Mike', 1]]);
});

const shadowland = (artistOf, albumArtist = 'Dark Moor', count = 10) => ({
  key: `${albumArtist.toLowerCase()}::shadowland`,
  album_artist: albumArtist,
  tracks: Array.from({ length: count }, (_, index) => ({ path: String(index + 1), artist: artistOf(index) })),
});

test('FTC-TAGS-051 a track artist credit puts the new artist in the tree at Save', () => {
  const view = tree([entry('Dark Moor', 2)]);

  view.apply(shadowland(() => 'Dark Moor'), [shadowland(index => (index === 1 || index === 2 ? 'Dark Moor2' : 'Dark Moor'))]);

  assert.deepEqual(view.read(), [['Dark Moor', 2], ['Dark Moor2', 1]]);
});

test('FTC-TAGS-051 restoring the last track credit takes the artist out of the tree at Save', () => {
  const view = tree([entry('Dark Moor', 2), entry('Dark Moor2', 1)]);

  // The card keeps the files the save does not edit; the save's album lists them all.
  view.apply(shadowland(index => (index === 1 || index === 2 ? 'Dark Moor2' : 'Dark Moor')), [shadowland(() => 'Dark Moor')], true);

  assert.deepEqual(view.read(), [['Dark Moor', 2]]);
});

test('FTC-TAGS-051 an album given back to an album the band already has counts once for each artist it credits', () => {
  const featured = shadowland(index => (index < 2 ? 'Dark Moor2' : 'Dark Moor'), 'Dark Moor', 9);
  const own = shadowland(() => 'Dark Moor', 'Dark Moor2', 1);
  const merged = shadowland(index => (index === 1 || index === 2 ? 'Dark Moor2' : 'Dark Moor'));
  const view = tree([entry('Dark Moor', 3), entry('Dark Moor2', 2)], [], [featured]);

  view.apply(own, [merged]);

  assert.deepEqual(view.read(), [['Dark Moor', 2], ['Dark Moor2', 1]]);
});

test('a credit the server splits into several artists is left to the server', () => {
  const view = tree([entry('Alpha', 1)]);

  view.apply({ key: 'alpha::x', album_artist: 'Alpha', tracks: [{ artist: 'Alpha' }] },
    [{ key: 'alpha::x', album_artist: 'Alpha', tracks: [{ artist: 'Alpha feat. Beta' }] }]);

  assert.deepEqual(view.read(), [['Alpha', 1]]);
});

test('a windowed tree changes only inside its window and keeps its count with it', () => {
  const view = tree([entry('Gamma', 2), entry('Kappa', 1), entry('Omega', 4)]);
  view.window(10, 50);

  // Held: its count. New and sorting among the held rows: inserted, and the tree counts one more artist.
  view.apply({ key: 'x::1', album_artist: 'Gamma', tracks: [] }, [{ key: 'x::1', album_artist: 'Lambda', tracks: [] }]);
  assert.deepEqual(view.read(), [['Gamma', 1], ['Kappa', 1], ['Lambda', 1], ['Omega', 4]]);
  assert.equal(view.state().artist_count, 51);
  assert.equal(view.state().artists_sidebar_start, 10);

  // Sorting before the window's first row or after its last: left to the next window read.
  view.apply({ key: 'x::2', album_artist: 'Omega', tracks: [] }, [{ key: 'x::2', album_artist: 'Alpha', tracks: [] }]);
  view.apply({ key: 'x::3', album_artist: 'Omega', tracks: [] }, [{ key: 'x::3', album_artist: 'Zeta', tracks: [] }]);
  assert.deepEqual(view.read(), [['Gamma', 1], ['Kappa', 1], ['Lambda', 1], ['Omega', 2]]);
  assert.equal(view.state().artist_count, 51);

  // A held artist that loses its last album leaves the window and the count.
  view.apply({ key: 'x::4', album_artist: 'Kappa', tracks: [] }, [{ key: 'x::4', album_artist: 'Omega', tracks: [] }]);
  assert.deepEqual(view.read(), [['Gamma', 1], ['Lambda', 1], ['Omega', 3]]);
  assert.equal(view.state().artist_count, 50);
});

test('a window at the start of the tree takes an artist sorting before its first row', () => {
  const view = tree([entry('Gamma', 2), entry('Kappa', 1)]);
  view.window(0, 900);

  view.apply({ key: 'x::1', album_artist: 'Gamma', tracks: [] }, [{ key: 'x::1', album_artist: 'Alpha', tracks: [] }]);

  assert.deepEqual(view.read(), [['Alpha', 1], ['Gamma', 1], ['Kappa', 1]]);
  assert.equal(view.state().artist_count, 901);
});

test('a window the server sends shows the saves still being written', () => {
  const view = tree([entry('Gamma', 2)]);
  view.apply({ key: 'x::1', album_artist: 'Gamma', tracks: [] }, [{ key: 'x::1', album_artist: 'Lambda', tracks: [] }]);

  const sent = view.serverWindow({
    artists_sidebar: [entry('Gamma', 2), entry('Kappa', 1), entry('Omega', 1)],
    artists_sidebar_start: 40,
    artist_count: 300,
  });

  assert.deepEqual(JSON.parse(JSON.stringify(sent.artists_sidebar.map(({ artist, count }) => [artist, count]))),
    [['Gamma', 1], ['Kappa', 1], ['Lambda', 1], ['Omega', 1]]);
  assert.equal(sent.artist_count, 301);
  assert.equal(sent.artists_sidebar_start, 40);
});
