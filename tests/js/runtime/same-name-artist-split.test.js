// Same-name artists split per album by MusicBrainz (D2 item 3, approved b3-3): the server
// names each proven group "Avelok (Poland)"; the tree, the gallery headers and the album
// details header draw "Avelok" with "(Poland)" dimmed. Every other name is drawn as before.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const repoRoot = path.join(__dirname, '..', '..', '..');
const template = fs.readFileSync(
  path.join(repoRoot, 'music_app', 'templates', 'components', 'navigation-tree-item.html'),
  'utf8',
);
const sources = [
  'music_app/static/js/navigation-tree.js',
  'music_app/static/js/runtime/view-state-helpers.js',
  'music_app/static/js/runtime/browser-navigation-helpers.js',
  'music_app/static/js/runtime/render-markup-helpers.js',
  'music_app/static/js/button-component.js',
  'music_app/static/js/runtime/gallery-main-components.js',
  'music_app/static/js/runtime/alert-components.js',
  'music_app/static/js/runtime/album-details-components.js',
].map((relativePath) => fs.readFileSync(path.join(repoRoot, relativePath), 'utf8'));

function load() {
  const context = {
    URL,
    URLSearchParams,
    escapeHtml: (value) => String(value ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;').replaceAll('"', '&quot;'),
    document: {
      getElementById(id) {
        return id === 'navigation-tree-item-template' ? { textContent: template } : null;
      },
    },
    state: { view: {} },
    location: { origin: 'http://localhost:5000' },
  };
  context.window = context;
  vm.createContext(context);
  sources.forEach((source) => vm.runInContext(source, context));
  return context;
}

const SPLIT = { 'Avelok (Poland)': 'Poland', 'Avelok (Spain)': 'Spain' };
const TREE = [
  { artist: 'Avelok', artist_display: 'Avelok', count: 1 },
  { artist: 'Avelok (Poland)', artist_display: 'Avelok (Poland)', count: 4 },
  { artist: 'Avelok (Spain)', artist_display: 'Avelok (Spain)', count: 3 },
  { artist: 'Avlen', artist_display: 'Avlen', count: 16 },
];

test('one helper splits a split label into its name and dimmed qualifier, and leaves every other name whole', () => {
  const context = load();
  context.applyArtistLabels({ split_artists: SPLIT });
  context.applyArtistLabels({ names: { '星門': 'Seimon' } });
  assert.deepEqual({ ...context.artistDisplayParts('Avelok (Poland)') },
    { name: 'Avelok', qualifier: '(Poland)', secondary: '(Poland)' });
  assert.deepEqual({ ...context.artistDisplayParts('Avelok') }, { name: 'Avelok', qualifier: '', secondary: '' });
  assert.deepEqual({ ...context.artistDisplayParts('星門') }, { name: '星門', qualifier: '', secondary: '(Seimon)' });
  // A real artist named with parentheses is no split group unless the server says so.
  assert.deepEqual({ ...context.artistDisplayParts('Foo (Live)') }, { name: 'Foo (Live)', qualifier: '', secondary: '' });
  // An original-script split name keeps its romanized form before the qualifier.
  context.applyArtistLabels({ split_artists: { '星門 (Japan)': 'Japan' } });
  assert.equal(context.artistDisplayParts('星門 (Japan)').secondary, '(Seimon) (Japan)');
});

test('the tree shows one row per proven identity with the country dimmed, and the plain name undimmed', () => {
  const context = load();
  const before = context.buildSidebarHtml({ surface: { active: 'albums' } }, TREE, {});
  const signatureBefore = context.buildSidebarStructureSignature(TREE);
  context.applyArtistLabels({ split_artists: SPLIT });
  const html = context.buildSidebarHtml({ surface: { active: 'albums' } }, TREE, {});
  assert.match(html, /Avelok <span class="navigation-tree-label-secondary">\(Poland\)<\/span>/);
  assert.match(html, /Avelok <span class="navigation-tree-label-secondary">\(Spain\)<\/span>/);
  assert.equal((html.match(/navigation-tree-label-secondary/g) || []).length, 2, 'plain Avelok and Avlen stay undimmed');
  // Rows stay addressed by their labels.
  assert.match(html, /data-sidebar-artist="Avelok \(Poland\)"/);
  assert.notEqual(context.buildSidebarStructureSignature(TREE), signatureBefore, 'the tree redraws when qualifiers arrive');
  // Unsplit names render byte-identically with or without the qualifier map.
  const unsplit = [TREE[0], TREE[3]];
  context.applyArtistLabels({ split_artists: { 'Avelok (Poland)': '', 'Avelok (Spain)': '' } });
  const plainBefore = context.buildSidebarHtml({ surface: { active: 'albums' } }, unsplit, {});
  context.applyArtistLabels({ split_artists: SPLIT });
  assert.equal(context.buildSidebarHtml({ surface: { active: 'albums' } }, unsplit, {}), plainBefore);
  assert.doesNotMatch(before, /navigation-tree-label-secondary/);
});

test('the gallery header and family headers show the split name with the qualifier dimmed', () => {
  const context = load();
  context.applyArtistLabels({ split_artists: SPLIT });
  const bar = context.buildGalleryBarHtml({ contextKind: 'artist', artist: 'Avelok (Poland)', albumCount: 4 });
  assert.match(bar, /<span data-gallery-context-name>Avelok<\/span><span class="gallery-artist-romanized" data-gallery-context-romanized>\(Poland\)<\/span><button class="gallery-info-button" type="button" data-artist-info-trigger="1" data-artist="Avelok \(Poland\)"/);
  const family = context.buildFamilyArtistHeaderHtml({ artist: 'Avelok (Spain)', albumCount: 3 });
  assert.match(family, /data-scroll-artist="Avelok \(Spain\)"/);
  assert.match(family, /<h2 class="artist-name">Avelok <span class="gallery-artist-romanized">\(Spain\)<\/span><\/h2>/);
  // The plain name and every unsplit artist keep their header exactly.
  for (const artist of ['Avelok', 'Avlen']) {
    const plainBar = context.buildGalleryBarHtml({ contextKind: 'artist', artist, albumCount: 1 });
    assert.match(plainBar, new RegExp(`<span data-gallery-context-name>${artist}</span><span class="gallery-artist-romanized" data-gallery-context-romanized hidden></span>`));
    assert.match(context.buildFamilyArtistHeaderHtml({ artist, albumCount: 1 }), new RegExp(`<h2 class="artist-name">${artist}</h2>`));
  }
});

test('the album details header shows the album group with the qualifier dimmed', () => {
  const context = load();
  context.applyArtistLabels({ split_artists: SPLIT });
  const album = { album_artist: 'Avelok', musicbrainz_artist: { split: true, canonical_name: 'Avelok', group_label: 'Avelok (Poland)' } };
  assert.equal(context.albumDisplayArtist(album), 'Avelok (Poland)');
  for (const layout of ['classic_bar', 'stacked_bar', 'editorial_canvas']) {
    const html = context.buildAlbumDetailsHeaderHtml({ layout, artist: context.albumDisplayArtist(album), album: 'Hunt', year: '2017' });
    assert.match(html, /Avelok <span class="album-details-header__aka">\(Poland\)<\/span>/, layout);
  }
  // An undecided album of the split name, and any unsplit album, keep the tag undimmed.
  assert.equal(context.albumDisplayArtist({ album_artist: 'Avelok', musicbrainz_artist: null }), 'Avelok');
  assert.equal(context.albumDisplayArtist({ album_artist: 'Avlen', musicbrainz_artist: { split: false, canonical_name: 'Avlen' } }), 'Avlen');
  const plain = context.buildAlbumDetailsHeaderHtml({ layout: 'classic_bar', artist: 'Avlen', album: 'Amber Cry' });
  assert.doesNotMatch(plain, /album-details-header__aka/);
});

test('each response adds the labels of its own artists; an empty label drops one, and only a change redraws', () => {
  const context = load();
  const signature = () => context.buildSidebarStructureSignature(TREE);
  context.applyArtistLabels({ split_artists: SPLIT, names: { '星門': 'Seimon' }, languages: { '星門': 'jpn' } });
  const labelled = signature();
  // Another page's labels, a page without any, and the same labels again keep the ones known.
  context.applyArtistLabels({ names: { '夜明け': '' } });
  context.applyArtistLabels(undefined);
  context.applyArtistLabels({ split_artists: SPLIT });
  assert.equal(context.artistDisplayParts('Avelok (Poland)').name, 'Avelok');
  assert.equal(context.artistDisplayParts('星門').secondary, '(Seimon)');
  assert.equal(signature(), labelled);
  // The split went away.
  context.applyArtistLabels({ split_artists: { 'Avelok (Poland)': '' } });
  assert.equal(context.artistDisplayParts('Avelok (Poland)').name, 'Avelok (Poland)');
  assert.equal(context.artistDisplayParts('Avelok (Spain)').name, 'Avelok');
  assert.notEqual(signature(), labelled);
});
