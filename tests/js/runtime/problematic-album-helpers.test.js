const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const helperPath = path.join(
  __dirname,
  '..',
  '..',
  '..',
  'music_app',
  'static',
  'js',
  'runtime',
  'problematic-album-helpers.js',
);
const helperSource = fs.readFileSync(helperPath, 'utf8');

function loadHelper(overrides = {}) {
  const context = {
    URLSearchParams,
  };
  Object.assign(context, overrides);
  vm.createContext(context);
  vm.runInContext(helperSource, context, { filename: helperPath });
  return context;
}

{
  const context = loadHelper();

  assert.equal(context.formatRuleFieldLabel('album_artist'), 'album artist');
  assert.equal(context.formatRepairFieldLabel('album_disc_marker'), 'Album + disc number');
  // A track is named by an opaque reference: its file name and format arrive beside it.
  const track = { path: 'TrackReference00000001', file_name: 'track01.mp3', file_format: 'mp3' };
  assert.equal(context.getTrackFileType(track), 'MP3');
  assert.equal(context.getTrackFileName(track), 'track01.mp3');
  assert.equal(context.getTrackFileName({ path: 'TrackReference00000001', filename: 'row.flac' }), 'row.flac');
  assert.equal(context.getTrackFileType({ path: 'TrackReference00000001' }), '');
}

{
  const context = loadHelper();
  const grouped = JSON.parse(JSON.stringify(context.groupProblemIgnoreItems([
    { album_group_key: 'a', artist: 'Broadcast', album: 'Tender Buttons', year: '2005', filename: 'b.flac' },
    { album_group_key: 'a', artist: 'Broadcast', album: 'Tender Buttons', year: '2005', filename: 'a.flac' },
    { album_group_key: 'b', artist: 'Autechre', album: 'Amber', year: '1994', filename: 'c.flac' },
  ])));

  assert.deepEqual(grouped.map((group) => group.key), ['b', 'a']);
  assert.deepEqual(grouped[1].items.map((item) => item.filename), ['a.flac', 'b.flac']);
  assert.equal(context.getProblemIgnoreGroupTitle(grouped[1]), 'Broadcast - Tender Buttons - 2005 (2 files)');
}

{
  const context = loadHelper();
  const album = {
    album_artist: 'Unknown Artist',
    raw_album_artist: 'Boards of Canada',
    name: 'Unknown Album',
    raw_name: 'Music Has the Right to Children',
    year: '1998',
    repair_preview_rows: [
      { field: 'album_artist', repaired: 'Boards of Canada' },
      { field: 'album', repaired: 'Music Has the Right to Children' },
    ],
    tracks: [
      { path: 'TrackReference00000001', file_name: 'one.flac', file_format: 'flac', title: 'One' },
      { path: 'TrackReference00000002', file_name: 'two.mp3', file_format: 'mp3', title: 'Two' },
    ],
  };

  assert.equal(
    context.buildDiscogsSearchUrl(album),
    'https://www.discogs.com/search/?q=Boards+of+Canada+Music+Has+the+Right+to+Children+1998&type=release',
  );
  assert.deepEqual(JSON.parse(JSON.stringify(context.getProblematicAlbumFileTypes(album))), ['FLAC', 'MP3']);
  assert.equal(context.getRepairRowFileType({ path: 'TrackReference00000001', file_format: 'flac' }), 'FLAC');
}
