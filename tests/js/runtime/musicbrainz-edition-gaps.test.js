// An album matched to an exact MusicBrainz edition in Problematic Files: the edition's tracks and discs its files lack.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const repoRoot = path.join(__dirname, '..', '..', '..');
const read = (relative) => fs.readFileSync(path.join(repoRoot, relative), 'utf8');
const ButtonComponent = require(path.join(repoRoot, 'music_app/static/js/button-component.js'));

const RELEASE = '00000000-0000-4000-8000-000000000442';

function gapsItem(gaps) {
  return {
    key: 'musicbrainz-album:harbor', entity_kind: 'musicbrainz_album', musicbrainz_album_key: 'harbor',
    name: 'Harbor Lights', album_artist: 'Harbor Field', year: 2006, detail_loaded: false,
    problem_reasons: [
      ...(gaps.missing_tracks?.length ? ['MBID: Missing tracks'] : []),
      ...(gaps.missing_discs?.length ? ['MBID: Missing CD'] : []),
      ...(gaps.absent_video_discs?.length ? ['MBID: Video disc not in your files'] : []),
    ],
    musicbrainz_edition_gaps: { album_key: 'harbor', release_mbid: RELEASE,
      musicbrainz_url: `https://musicbrainz.org/release/${RELEASE}`, missing_tracks: [], missing_discs: [],
      absent_video_discs: [], ...gaps },
  };
}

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

const text = (html) => html.replace(/<[^>]+>/g, ' ').replace(/&#39;/g, "'").replace(/\s+/g, ' ').trim();

test('an exact edition lists the tracks its files lack, by disc and position, with the release page', () => {
  const item = gapsItem({ missing_tracks: [
    { disc: 1, position: 8, title: 'Eighth Wave', disc_track_count: 12 },
    { disc: 1, position: 11, title: 'Low Tide', disc_track_count: 12 }] });
  const html = loadContext().buildMusicBrainzAlbumProblemDetail(item);

  assert.match(html, /MBID: Missing tracks/);
  assert.match(text(html), /MusicBrainz's edition has 12 tracks on disc 1; these aren't in your files:/);
  assert.match(text(html), /8 Eighth Wave/);
  assert.match(text(html), /11 Low Tide/);
  assert.match(html, new RegExp(`https://musicbrainz.org/release/${RELEASE}`));
});

test('an audio disc no file holds is a missing CD; a video disc is only noted and the album still matches', () => {
  const item = gapsItem({
    missing_discs: [{ position: 1, format: 'CD', title: null, track_count: 11, disc_count: 2 }],
    absent_video_discs: [{ position: 3, format: 'DVD-Video', title: 'Live in Harbor', track_count: 15, disc_count: 3 }],
  });
  const html = text(loadContext().buildMusicBrainzAlbumProblemDetail(item));

  assert.match(html, /MBID: Missing CD/);
  assert.match(html, /CD 1 of 2 isn't in your files \(11 tracks\)\./);
  assert.match(html, /DVD-Video 3 \(15 tracks\) isn't in your files\. The album still matches this edition\./);
  assert.doesNotMatch(html, /these aren't in your files:/, 'no missing-track list');
});

test('a vinyl side or digital medium no file holds names its own format', () => {
  const item = gapsItem({ missing_discs: [{ position: 2, format: 'Digital Media', title: null, track_count: 4, disc_count: 2 }] });
  assert.match(text(loadContext().buildMusicBrainzAlbumProblemDetail(item)),
    /Digital Media 2 of 2 isn't in your files \(4 tracks\)\./);
});

test('a listed album keeps its edition labels when its problem detail arrives', () => {
  const context = loadContext();
  const row = { ...gapsItem({ missing_tracks: [{ disc: 1, position: 8, title: 'Eighth Wave', disc_track_count: 12 }] }),
    key: 'album-9', entity_kind: undefined };
  const merged = context.withRowMusicBrainzLabels(row, { key: 'album-9', problem_reasons: ['Missing year'] });
  assert.deepEqual([...merged.problem_reasons], ['Missing year', 'MBID: Missing tracks']);
});
