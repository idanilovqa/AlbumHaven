const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const context = vm.createContext({});
vm.runInContext(
  fs.readFileSync(path.join(__dirname, '../../../music_app/static/js/runtime/loader-status-helpers.js'), 'utf8'),
  context,
);

test('the one-time song pass shows its progress while it runs', () => {
  const lines = context.buildLoaderStatusLines({
    track_identity_backfill_in_progress: true,
    track_identity_backfill_checked: 1500,
    track_identity_backfill_total: 163000,
  });
  const line = lines.find((entry) => entry.title === 'Finding songs and credits on MusicBrainz');
  assert.ok(line, 'the status line is shown');
  assert.equal(line.detail, '1,500 of 163,000 albums');
});

test('the song pass line is gone once the pass completes', () => {
  const lines = context.buildLoaderStatusLines({ track_identity_backfill_in_progress: false });
  assert.equal(lines.some((entry) => entry.title === 'Finding songs and credits on MusicBrainz'), false);
});

test('the one-time album lineup pass shows its progress only while it runs', () => {
  const lines = context.buildLoaderStatusLines({
    album_lineup_fill_in_progress: true,
    album_lineup_fill_checked: 1250,
    album_lineup_fill_total: 21000,
  });
  const line = lines.find((entry) => entry.title === 'Working out album lineups');
  assert.ok(line, 'the status line is shown');
  assert.equal(line.detail, '1,250 of 21,000 albums');
  const done = context.buildLoaderStatusLines({ album_lineup_fill_in_progress: false });
  assert.equal(done.some((entry) => entry.title === 'Working out album lineups'), false);
});

test('the one-time pass over members\' Discogs pages shows its progress only while it runs', () => {
  const title = "Finding members' other bands on Discogs";
  const lines = context.buildLoaderStatusLines({
    family_discogs_fill_in_progress: true, family_discogs_fill_checked: 40, family_discogs_fill_total: 1300,
  });
  assert.equal(lines.find((entry) => entry.title === title)?.detail, '40 of 1,300 people');
  const done = context.buildLoaderStatusLines({ family_discogs_fill_in_progress: false });
  assert.equal(done.some((entry) => entry.title === title), false);
});
