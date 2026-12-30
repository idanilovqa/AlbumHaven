// An album that is the bonus disc of another local album's edition, in Problematic Files.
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
  for (const name of ['markup-format-helpers', 'alert-components', 'compact-data-table', 'album-details-components',
    'album-research', 'album-page-link', 'musicbrainz-album-info', 'utility-list-builders',
    'musicbrainz-corrections']) {
    vm.runInContext(read(`music_app/static/js/runtime/${name}.js`), context);
  }
  return context;
}

const text = (html) => html.replace(/<\/button>/g, '').replace(/<[^>]+>/g, ' ').replace(/&#39;/g, "'").replace(/\s+/g, ' ').trim();

const BONUS_ITEM = {
  key: 'musicbrainz-album:lanternfish orchard::nine nights after', entity_kind: 'musicbrainz_album',
  musicbrainz_album_key: 'lanternfish orchard::nine nights after', name: 'Nine Nights After',
  album_artist: 'Lanternfish Orchard', year: 2008, detail_loaded: false,
  problem_reasons: ['MBID: Bonus disc of another album'],
  musicbrainz_bonus_disc_of: { album_key: 'lanternfish orchard::ten floors below', title: 'Ten Floors Below',
                               disc_position: 2, disc_title: 'Nine Nights After' },
};

test('a bonus disc of another album shows its label and names that album, as a link, and the disc', () => {
  const html = loadContext().buildMusicBrainzAlbumProblemDetail(BONUS_ITEM);
  assert.match(html, /MBID: Bonus disc of another album/);
  assert.match(text(html), /Bonus disc of Ten Floors Below, CD 2 • Nine Nights After/);
  assert.match(html, /<button type="button" class="ui-text-link" data-open-album-key="lanternfish orchard::ten floors below" data-open-album-title="Ten Floors Below">Ten Floors Below<\/button>/);
});

test('the bonus disc link opens the main album above Problematic Files', () => {
  const source = read('music_app/static/js/runtime/bootstrap-utility-event-handlers.js');
  assert.match(source, /closest\('\[data-open-album-key\]'\)/);
  assert.match(source, /openTrackModal\(\{ album_key: key, key, title: albumLink\.dataset\.openAlbumTitle \|\| '', preview_only: true, tracks: \[\] \}, \{ foreground: true \}\)/);
});
