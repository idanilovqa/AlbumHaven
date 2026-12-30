const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const staticJs = path.join(__dirname, '../../../music_app/static/js');
function load() {
  const context = vm.createContext({ window: {} });
  for (const file of ['runtime/markup-format-helpers.js', 'button-component.js', 'runtime/gallery-album-types.js']) {
    vm.runInContext(fs.readFileSync(path.join(staticJs, file), 'utf8'), context, { filename: file });
  }
  context.ButtonComponent ??= context.window.ButtonComponent;
  return context;
}
const plain = (value) => JSON.parse(JSON.stringify(value));
const album = (key, type_key, release_key = `mb:${key}`) => ({ key, type_key, release_key });

test('an album\'s type is the server\'s: nothing is guessed from its title or tags', () => {
  const context = load();
  assert.equal(context.galleryAlbumType({ type_key: 'boxset' }), 'boxset');
  assert.equal(context.galleryAlbumType({ name: 'Live at Home', is_compilation: true, release_type: 'live' }), '');
  assert.deepEqual(['studio', 'ep', 'live', 'unknown', undefined].map((type_key) => context.galleryAlbumSection({ type_key })),
    ['studio_ep', 'studio_ep', 'live', 'unknown', '']);
});

test('the menu lists the core types, the others the view holds, and Unknown type while there is one or a type was chosen', () => {
  const context = load();
  const rows = (albums, hidden) => plain(context.galleryAlbumTypeRows(albums, hidden));
  assert.deepEqual(rows([album('a', 'studio')]).map((row) => row.key), ['studio', 'ep', 'live', 'demo', 'compilation', 'single']);
  assert.deepEqual(rows([album('a', 'studio')]).filter((row) => !row.disabled).map((row) => row.key), ['studio'],
    'a type the view does not hold cannot be turned off');
  assert.deepEqual(rows([album('a', 'remix'), album('b', 'boxset'), album('c', 'unknown'), { key: 'd' }], ['live']).map((row) => row.key),
    ['studio', 'ep', 'live', 'demo', 'compilation', 'single', 'boxset', 'remix', 'unknown']);
  const last = rows([album('a', 'studio'), { ...album('b', 'demo'), type_chosen: true }]).at(-1);
  assert.deepEqual([last.key, last.disabled], ['unknown', true], 'its Fix is where a chosen type is changed or taken back');
  const live = rows([], ['live']).find((row) => row.key === 'live');
  assert.deepEqual([live.selected, live.disabled], [false, false], 'a type turned off can always be turned on again');
  const html = context.buildGalleryAlbumTypeRowsHtml(context.galleryAlbumTypeRows([album('c', 'unknown')]));
  assert.equal(html.match(/data-gallery-fix-types/g).length, 1);
  assert.match(html, /data-gallery-album-type="unknown"[\s\S]*data-gallery-fix-types/);
});

test('albums group by fixed section in release order, a section of one type named by it', () => {
  const context = load();
  const sections = (albums) => plain(context.groupGalleryAlbumsBySection(albums))
    .map((section) => [section.title, section.albums.map((item) => item.key)]);
  assert.deepEqual(sections([album('a', 'live'), album('b', 'studio'), album('c', 'live'), album('d', 'ep')]),
    [['Studio & EP', ['b', 'd']], ['Live Albums', ['a', 'c']]]);
  assert.deepEqual(sections([album('a', 'ep')]), [['EPs', ['a']]]);
  assert.deepEqual(sections([album('a', 'unknown'), { key: 'b' }]), [['Unknown Type', ['a']], ['Type Not Looked Up Yet', ['b']]]);
});

test('a subsection follows its section\'s other albums, and holds only albums of that section', () => {
  const context = load();
  const layout = {
    sections: [{ id: 1, parent: 'studio_ep', name: 'Early' }, { id: 2, parent: 'live', name: 'Radio' }, { id: 3, parent: 'live', name: 'Empty' }],
    // "moved" was a studio album when it was put in Early.
    albums: { 'mb:first': 1, 'mb:third': 1, 'mb:moved': 1, 'mb:radio': 2, 'mb:gone': 2 },
  };
  assert.deepEqual(plain(context.groupGalleryAlbumsBySection([
    album('first', 'studio'), album('second', 'studio'), album('third', 'ep'), album('moved', 'live'), album('radio', 'live'),
  ], layout)).map(({ title, albums, subsections }) => [title, albums.map((item) => item.key),
    subsections.map((subsection) => [subsection.title, subsection.albums.map((item) => item.key)])]), [
    ['Studio & EP', ['second'], [['Early', ['first', 'third']]]],
    ['Live Albums', ['moved'], [['Radio', ['radio']]]],
  ]);
});

test('one shown artist is sectioned, reached by a search or not; a list of many is not', () => {
  const { showsGalleryAlbumSections: shows } = load();
  assert.equal(shows({ selected_artist: 'Lantern Choir' }), true);
  assert.equal(shows({}), false);
  assert.equal(shows({ query: 'moon' }), false);
  assert.equal(shows({ selected_artist: 'Lantern Choir', query: 'lantern' }), true);
  assert.equal(shows({ selected_artist: 'Lantern Choir', selected_artist_family_display_mode: 'chronological' }), false);
});

test('sections sort by the year and title an album shows: a correction counts while it is shown, the tag otherwise', () => {
  const { galleryAlbumsByShownYear: sorted } = load();
  const middle = { name: 'Middle', year: '1990' };
  const names = (albums) => plain(sorted(albums)).map((item) => item.name);
  assert.deepEqual(names([middle, { name: 'Zeta', year: '1990', display_title: 'Amber' }]), ['Zeta', 'Middle']);
  assert.deepEqual(names([{ name: 'Zeta', year: '1990' }, middle]), ['Middle', 'Zeta'], 'after an undo the file\'s title applies again');
  assert.deepEqual(names([middle, { name: 'Zeta', year: '2009', display_year: '1974' }]), ['Zeta', 'Middle']);
  assert.deepEqual(names([middle, { name: 'Zeta', year: '1974' }, { name: 'Undated', year: '' }]), ['Zeta', 'Middle', 'Undated']);
});

test('split albums are no type row: the Split Albums control of the same menu shows or hides them', () => {
  const context = load();
  const keys = (hidden) => plain(context.galleryAlbumTypeRows([album('a', 'split'), album('b', 'live')], hidden)).map((row) => row.key);
  assert.equal(keys([]).includes('split'), false);
  assert.equal(keys(['split']).includes('split'), false);
});
