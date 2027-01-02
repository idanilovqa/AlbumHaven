const assert = require('node:assert/strict');
const path = require('node:path');
const test = require('node:test');
const { pathToFileURL } = require('node:url');

const helperUrl = pathToFileURL(path.join(
  __dirname,
  '..',
  'e2e',
  'helpers',
  'rendererReconciliationHelpers.js',
)).href;

test('normalizeAlbum uses declared preview membership instead of representative tracks', async () => {
  const { normalizeAlbum } = await import(helperUrl);

  for (const trackCount of [14, 15]) {
    const normalized = normalizeAlbum({
      name: 'Studio Records',
      preview_only: true,
      track_count_preview: trackCount,
      tracks: [{ path: 'D:\\Synthetic Music\\DDT\\Studio Records\\01.mp3' }],
      year: 1999,
    });

    assert.equal(normalized.trackCount, trackCount);
  }
});

test('normalizeAlbum uses hydrated membership for full albums', async () => {
  const { normalizeAlbum } = await import(helperUrl);
  const tracks = Array.from({ length: 14 }, (_value, index) => ({
    path: `D:\\Synthetic Music\\DDT\\Studio Records\\${index + 1}.mp3`,
  }));

  const normalized = normalizeAlbum({
    name: 'Studio Records',
    preview_only: false,
    track_count_preview: 15,
    tracks,
    year: 1999,
  });

  assert.equal(normalized.trackCount, 14);
});

test('normalizeAlbum retains a compact preview count without representative tracks', async () => {
  const { normalizeAlbum } = await import(helperUrl);

  const normalized = normalizeAlbum({
    name: 'Studio Records',
    preview_only: true,
    track_count_preview: 13,
    tracks: [],
    year: 1999,
  });

  assert.equal(normalized.trackCount, 13);
});

test('effectiveArtistGroups falls back to split selected-artist groups', async () => {
  const { effectiveArtistGroups } = await import(helperUrl);
  const primary = [{ artist: 'Ария', albums: [{ name: 'Primary album' }] }];
  const family = [{ artist: 'Family', albums: [{ name: 'Family album' }] }];

  assert.deepEqual(
    effectiveArtistGroups({
      artist_groups: [],
      primary_artist_groups: primary,
      family_artist_groups: family,
    }),
    [...primary, ...family],
  );
});

test('readRendererView takes from the page only what the inventory reads', async () => {
  const { effectiveArtistGroups, normalizeAlbum, readRendererView } = await import(helperUrl);
  const album = {
    cover: 'x'.repeat(1000),
    name: 'Studio Records',
    track_count: 9,
    tracks: [{ path: 'one.flac' }, { path: 'two.flac' }],
    year: '1988',
  };
  const preview = { name: 'Preview', preview_only: true, track_count_preview: 13, tracks: [{}], year: '1999' };
  const view = { album_count: 2, artist_groups: [{ albums: [album, preview], artist: 'Artist' }], sidebar: ['x'] };
  assert.equal(readRendererView(), null);
  globalThis.state = { view };
  try {
    const read = JSON.parse(JSON.stringify(readRendererView()));
    assert.equal(read.album_count, 2);
    assert.equal(read.artist_groups[0].artist, 'Artist');
    assert.deepEqual(
      effectiveArtistGroups(read)[0].albums.map(normalizeAlbum),
      view.artist_groups[0].albums.map(normalizeAlbum),
    );
    assert.doesNotMatch(JSON.stringify(read), /flac|xxx|sidebar/);
  } finally {
    delete globalThis.state;
  }
});
