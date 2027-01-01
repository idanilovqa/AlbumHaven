const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const runtime = path.join(__dirname, '../../../music_app/static/js/runtime');
const context = vm.createContext({ getAlbumRequestKey: (album) => album.key });
for (const file of ['gallery-album-types.js', 'gallery-section-draft.js']) {
  vm.runInContext(fs.readFileSync(path.join(runtime, file), 'utf8'), context, { filename: file });
}
const { GallerySubsectionDraft, GalleryAlbumTypeDraft } = vm.runInContext('({ GallerySubsectionDraft, GalleryAlbumTypeDraft })', context);
const plain = (value) => JSON.parse(JSON.stringify(value));
const album = (key, type_key, more = {}) => ({ key, type_key, release_key: `mb:${key}`, ...more });
const layout = (more = {}) => ({
  artist_id: 7, revision: 3,
  sections: [{ id: 1, parent: 'studio_ep', name: 'Early' }, { id: 2, parent: 'live', name: 'Radio' }],
  albums: { 'mb:first': 1, 'mb:moved': 1 }, ...more,
});
const albums = [album('first', 'studio'), album('second', 'ep'), album('moved', 'live'), album('gig', 'live'), album('odd', 'unknown'), { key: 'waiting' }];
const shown = (draft) => Object.fromEntries(draft.lanes(albums).flatMap((group) => group.lanes)
  .map((lane) => [lane.key, plain(lane.albums.map((item) => item.key))]));
const lane = (draft, key) => draft.lanes(albums).flatMap((group) => group.lanes).find((item) => item.key === key);

test('lanes show each album once in its own section, in the order given; an album without a type is in none', () => {
  assert.deepEqual(shown(new GallerySubsectionDraft(layout())), {
    'studio_ep/': ['second'], 'studio_ep/1': ['first'], 'live/': ['moved', 'gig'], 'live/2': [],
  });
});

test('an album moves only inside its own section; one whose type changed stands outside every subsection of the new one', () => {
  const draft = new GallerySubsectionDraft(layout());
  const [first, , moved] = albums;
  assert.equal(draft.move(first, lane(draft, 'live/2')), false);
  assert.equal(draft.move(first, lane(draft, 'studio_ep/1')), false, 'it is already there');
  assert.equal(draft.changed(), false);
  assert.equal(draft.canMove(moved, lane(draft, 'live/')), false, 'it is already there, and nothing asks about it');
  const back = { ...moved, type_key: 'studio' };
  assert.equal(draft.placed(back).name, 'Early', 'its type changed back, it is in its subsection again');
  assert.equal(draft.move(first, lane(draft, 'studio_ep/')), true);
  assert.deepEqual(plain(draft.request().albums), { 'mb:first': null }, 'the save leaves the stored place of the other alone');
  assert.equal(draft.move(first, lane(draft, 'studio_ep/1')), true);
  assert.equal(draft.changed(), false, 'a move taken back is no change');
  assert.equal(draft.move(moved, lane(draft, 'live/2')), true);
  assert.deepEqual(plain(draft.request().albums), { 'mb:moved': 2 }, 'placed by hand in the new section, that is its place');
});

test('opened on a few of the artist\'s albums, a save names only the moves and a lane counts its albums that are away', () => {
  const draft = new GallerySubsectionDraft(layout({ albums: { 'mb:first': 1, 'mb:elsewhere': 1, 'mb:gone': 2 } }));
  const few = [album('second', 'ep')];
  const lanes = draft.lanes(few).flatMap((group) => group.lanes);
  assert.deepEqual(plain(lanes.map((item) => [item.key, item.albums.length, item.away])),
    [['studio_ep/', 1, 0], ['studio_ep/1', 0, 2], ['live/', 0, 0], ['live/2', 0, 1]]);
  assert.equal(draft.move(few[0], lanes[1]), true);
  assert.deepEqual(plain(draft.request().albums), { 'mb:second': 1 }, 'the albums that are away are not named, so they keep their place');
  assert.deepEqual(plain(draft.request().sections), plain(layout().sections));
});

test('subsections are created with a free name, renamed and deleted; a deleted one frees its albums', () => {
  const draft = new GallerySubsectionDraft(layout());
  const added = draft.add('studio_ep');
  assert.equal(draft.add('studio_ep').name, 'New subsection 2');
  draft.move(albums[1], lane(draft, `studio_ep/${added.id}`));
  draft.move(albums[0], lane(draft, `studio_ep/${added.id}`));
  draft.remove(added.id);
  assert.deepEqual(shown(draft)['studio_ep/'], ['first', 'second']);
  assert.deepEqual(plain(draft.request().albums), { 'mb:first': null });
  draft.rename(2, '  ');
  assert.match(draft.problem(), /name/);
  draft.rename(2, 'Radio nights');
  assert.equal(draft.problem(), '');
  draft.add('live').name = 'radio  NIGHTS ';
  assert.match(draft.problem(), /Two subsections/);
});

test('changes go on a newer version: renames, removals, additions and moves, less what it no longer has', () => {
  const draft = new GallerySubsectionDraft(layout());
  const twin = draft.add('live');
  draft.rename(twin.id, 'Bootlegs');
  const own = draft.add('studio_ep');
  draft.rename(1, 'First years');
  draft.move(albums[3], lane(draft, `live/${twin.id}`));
  draft.move(albums[1], lane(draft, `studio_ep/${own.id}`));
  draft.move(albums[2], lane(draft, 'live/2'));
  // Meanwhile: "Radio" deleted, "Bootlegs" made, another album placed.
  draft.rebase({ artist_id: 7, revision: 5, albums: { 'mb:first': 1, 'mb:other': 9 },
    sections: [{ id: 1, parent: 'studio_ep', name: 'Early' }, { id: 9, parent: 'live', name: 'bootlegs' }] });
  const body = draft.request();
  assert.equal(body.revision, 5);
  assert.deepEqual(plain(body.sections), [
    { id: 1, parent: 'studio_ep', name: 'First years' }, { id: 9, parent: 'live', name: 'bootlegs' },
    { id: own.id, parent: 'studio_ep', name: own.name },
  ]);
  assert.deepEqual(plain(body.albums), { 'mb:gig': 9, 'mb:second': own.id });
});

test('types: only albums no source types are listed; a type given is taken back by moving to Unknown', () => {
  const draft = new GalleryAlbumTypeDraft();
  const chosen = album('mine', 'live', { type_chosen: true });
  const list = [...albums, chosen];
  const keys = (key) => plain(draft.lanes(list).flatMap((group) => group.lanes).find((item) => item.key === key).albums.map((item) => item.key));
  assert.deepEqual([keys('unknown'), keys('live'), keys('studio')], [['odd'], ['mine'], []]);
  assert.equal(draft.move(albums[4], { id: 'demo' }), true);
  assert.equal(draft.move(chosen, { id: 'unknown' }), true);
  assert.deepEqual(plain(draft.request().albums), { odd: 'demo', mine: null });
  draft.move(albums[4], { id: 'unknown' });
  draft.move(chosen, { id: 'live' });
  assert.equal(draft.changed(), false);
});

test('an artist has up to a hundred subsections: no more is offered after that', () => {
  const draft = new GallerySubsectionDraft(layout());
  for (let count = draft.sections.length; count < 99; count += 1) draft.add('live');
  assert.equal(draft.canAdd() && draft.lanes(albums).every((group) => group.canAdd), true);
  draft.add('live');
  assert.equal(draft.canAdd() || draft.lanes(albums).some((group) => group.canAdd), false);
  assert.equal(new GalleryAlbumTypeDraft().canAdd(), false);
});
