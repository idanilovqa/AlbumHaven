// An album that holds songs of another album, in Problematic Files.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const repoRoot = path.join(__dirname, '..', '..', '..');
const read = (relative) => fs.readFileSync(path.join(repoRoot, relative), 'utf8');
const ButtonComponent = require(path.join(repoRoot, 'music_app/static/js/button-component.js'));

function loadContext() {
  const context = {
    console, ButtonComponent,
    state: { utility: { problematicFiles: [] } },
    document: { querySelector: () => null },
    window: { open: () => {}, AlbumHavenCapabilities: { allows: () => true } },
    buildUtilityAlbumArtbox: (_album, { label }) => `<span class="album-artbox" aria-label="${label}"></span>`,
  };
  vm.createContext(context);
  for (const name of ['markup-format-helpers', 'alert-components', 'compact-data-table', 'utility-list-builders',
    'musicbrainz-corrections']) {
    vm.runInContext(read(`music_app/static/js/runtime/${name}.js`), context);
  }
  return context;
}

const text = (html) => html.replace(/<\/button>/g, '').replace(/<[^>]+>/g, ' ').replace(/&#39;/g, "'").replace(/\s+/g, ' ').trim();

const item = (albums) => ({
  key: 'musicbrainz-album:harbor lanterns::greatest hits', entity_kind: 'musicbrainz_album',
  musicbrainz_album_key: 'harbor lanterns::greatest hits', name: 'Greatest Hits',
  album_artist: 'Harbor Lanterns', year: 2001, detail_loaded: false,
  problem_reasons: ['Mixed track list'],
  mixed_track_list: { albums, songs: [] },
});
const BEST_OF = { album_key: 'harbor lanterns::best of', title: 'Best Of' };
const RARITIES = { album_key: 'harbor lanterns::rarities', title: 'Rarities' };

test('a mixed track list shows its label once, as a problem, and names the other album', () => {
  const html = loadContext().buildMusicBrainzAlbumProblemDetail(item([BEST_OF]));
  assert.equal(html.split('Mixed track list').length - 1, 1, 'the label stands once');
  assert.match(html, /data-alert-label="error"[^>]*>Mixed track list</, 'a problem of the local copy is red');
  assert.match(text(html), /This album holds songs of another album: Best Of\. Move them back to it with Edit Tags\./);
  assert.doesNotMatch(html, /data-open-album-key="harbor lanterns::best of"/, 'an album without songs is not a link');
});

test('songs of several albums name each album', () => {
  const html = loadContext().buildMusicBrainzAlbumProblemDetail(item([BEST_OF, RARITIES]));
  assert.match(text(html), /This album holds songs of other albums: Best Of, Rarities\. Move them back with Edit Tags\./);
});

test('an album without foreign songs says nothing about a mixed track list', () => {
  const context = loadContext();
  assert.equal(context.buildMixedTrackListHtml(undefined), '');
  assert.equal(context.buildMixedTrackListHtml({ albums: [] }), '');
});

test('an album named apart from its matched release shows both names under its label', () => {
  const context = loadContext();
  const html = context.buildMusicBrainzAlbumProblemDetail({
    key: 'musicbrainz-album:harbor lanterns::low tide demos', entity_kind: 'musicbrainz_album',
    musicbrainz_album_key: 'harbor lanterns::low tide demos', name: 'Low Tide Demos',
    album_artist: 'Harbor Lanterns', detail_loaded: false, problem_reasons: ['MBID: Album name differs'],
    musicbrainz_album_name: { local: 'Low Tide Demos', release: 'Low Tide' },
  });
  assert.match(html, /data-alert-label="warning"[^>]*>MBID: Album name differs</, 'kept by choice: a suggestion');
  assert.match(text(html), /Named “Low Tide Demos”; its MusicBrainz release is “Low Tide”\./);
  assert.equal(context.buildMusicBrainzAlbumNameHtml(undefined), '');
  assert.equal(context.buildMusicBrainzAlbumNameHtml({ local: 'Low Tide', release: '' }), '');
});
