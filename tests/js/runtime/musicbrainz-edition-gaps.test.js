// An album matched to an exact MusicBrainz edition in Problematic Files: the edition's tracks and discs its files lack.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');
const albumProblemDetailModules = require('../helpers/album-problem-detail-modules.js');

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
    ],
    musicbrainz_edition_gaps: { album_key: 'harbor', release_mbid: RELEASE,
      musicbrainz_url: `https://musicbrainz.org/release/${RELEASE}`, missing_tracks: [], missing_discs: [], ...gaps },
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
  for (const name of [...albumProblemDetailModules, 'musicbrainz-corrections']) {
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

test('an audio disc no file holds is a missing CD, with no missing-track list', () => {
  const item = gapsItem({
    missing_discs: [{ position: 1, format: 'CD', title: null, track_count: 11, disc_count: 2 }] });
  const html = text(loadContext().buildMusicBrainzAlbumProblemDetail(item));

  assert.match(html, /MBID: Missing CD/);
  assert.match(html, /CD 1 of 2 isn't in your files \(11 tracks\)\./);
  assert.doesNotMatch(html, /these aren't in your files:/, 'no missing-track list');
});

test('a video disc is no edition label: neither the label row nor a kept row label names it', () => {
  const context = loadContext();
  const label = 'MBID: Video disc not in your files';
  const row = { key: 'album-9', problem_reasons: ['Missing year', label] };
  assert.doesNotMatch(context.buildMusicBrainzLabelRowHtml(row), /Video disc/);
  const merged = context.withRowMusicBrainzLabels(row, { key: 'album-9', problem_reasons: [] });
  assert.deepEqual([...merged.problem_reasons], []);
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

test('a listed album keeps its link and key when its problem detail brings none', () => {
  const link = { state: null, connected: null };
  const merged = loadContext().withRowMusicBrainzLabels(
    { key: 'album-9', musicbrainz_album_key: 'album-9', musicbrainz_link: link, problem_reasons: ['Missing year'] },
    { key: 'album-9', problem_reasons: ['Missing year'] });
  assert.equal(merged.musicbrainz_album_key, 'album-9');
  assert.deepEqual(merged.musicbrainz_link, link);
});

test('a best-fit edition lists the longer tracks your tracks add up to, past an hour too', () => {
  const item = { ...gapsItem({}), musicbrainz_edition_gaps: undefined,
    problem_reasons: ['MBID: Edition missing on MusicBrainz'],
    musicbrainz_edition_mapping: { album_key: 'harbor', release_mbid: RELEASE,
      musicbrainz_url: `https://musicbrainz.org/release/${RELEASE}`, tracks: [
        { disc: 1, position: 1, title: 'First Act', length_s: 2365, local_tracks: [1, 2, 3], local_s: 2363.5 },
        { disc: 2, position: 1, title: 'Fourth Act', length_s: 4132, local_tracks: [7, 8, 9, 11], local_s: 4131 }] } };
  const html = loadContext().buildMusicBrainzAlbumProblemDetail(item);

  assert.match(html, /MBID: Edition missing on MusicBrainz/);
  assert.match(text(html), /No MusicBrainz edition has your tracklist\. On the closest edition, your tracks add up to these longer tracks:/);
  assert.match(text(html), /First Act 39:25 1, 2, 3 39:24/);
  assert.match(text(html), /Fourth Act 1:08:52 7, 8, 9, 11 1:08:51/);
  assert.match(html, new RegExp(`https://musicbrainz.org/release/${RELEASE}`));
});

test('an edition repeating a title and its length lists those tracks beside your files', () => {
  const item = { ...gapsItem({}), musicbrainz_edition_gaps: undefined,
    problem_reasons: ['MBID: Remote info update needed'],
    musicbrainz_copied_lengths: { album_key: 'harbor', release_mbid: RELEASE,
      musicbrainz_url: `https://musicbrainz.org/release/${RELEASE}`, tracks: [
        { disc: 1, position: 7, title: 'Interlude', length_s: 162, local_s: 100 },
        { disc: 1, position: 9, title: 'Interlude', length_s: 162, local_s: null }] } };
  const html = text(loadContext().buildMusicBrainzAlbumProblemDetail(item));

  assert.match(html, /MBID: Remote info update needed/);
  assert.match(html, /MusicBrainz gives these tracks the same title and the same length to the second, so the length is likely copied from one to another:/);
  assert.match(html, /7 Interlude 2:42 1:40/);
  assert.match(html, /9 Interlude 2:42 —/);
});

test('an exact edition track several files hold lists each file and their sum, and suggests joining them', () => {
  const item = { ...gapsItem({}), musicbrainz_edition_gaps: undefined,
    problem_reasons: ['MBID: Tracks need combining'],
    musicbrainz_tracks_to_combine: { album_key: 'harbor', release_mbid: RELEASE,
      musicbrainz_url: `https://musicbrainz.org/release/${RELEASE}`, tracks: [
        { disc: 1, position: 1, title: 'Harbor Suite', length_s: 900, local_s: 899, files: [
          { track_number: 1, title: 'Harbor Suite I', length_s: 300 },
          { track_number: 2, title: 'Harbor Suite II', length_s: 310 },
          { track_number: 3, title: 'Harbor Suite III', length_s: 289 }] }] } };
  const html = loadContext().buildMusicBrainzAlbumProblemDetail(item);

  assert.match(html, /MBID: Tracks need combining/);
  assert.match(text(html), /On MusicBrainz these files are one track\. Join them into one file, or keep them as its parts:/);
  assert.match(text(html), /Track on MusicBrainz Length Your tracks Together/);
  assert.match(text(html), /Harbor Suite 15:00 1\. Harbor Suite I · 5:00 2\. Harbor Suite II · 5:10 3\. Harbor Suite III · 4:49 14:59/);
  assert.match(text(html), /Suggested: join these files into one track/);
  assert.match(html, new RegExp(`https://musicbrainz.org/release/${RELEASE}`));
  assert.doesNotMatch(html, /<button[^>]*>[^<]*Join/, 'joining is a suggestion, never a button');
});
