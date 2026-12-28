import { WRITE_UNDO_SONGS } from './editsQueueWriteUndoFixture.js';
import { runIsolatedSetupStatement } from './postgresProjectionFixture.js';

// The Flat view's changes: an album with files (editsQueueWriteUndoFixture.js), whose title Edit Tags changes, among
// albums of one song and no file, each matched to a release that writes the song in capitals, and a loose track whose
// title waits for approval. Three artists: a small first letter stands after every capital.
const BLOCKS = [{ artist: 'Brass Orchard', albums: 50 }, { artist: null, albums: 45 }, { artist: 'ash Meadow', albums: 40 }];
const ALBUMS = BLOCKS.reduce((sum, block) => sum + block.albums, 0);
const LOOSE_AFTER = 20;
const number3 = (number) => String(number).padStart(3, '0');
const LIBRARY = `(select libraries.id from library.libraries libraries
  join app.bootstrap_owners owners on owners.account_id = libraries.owner_account_id
  where owners.owner_key = 'local-bootstrap-owner' and libraries.library_kind = 'local' order by libraries.id limit 1)`;
const GROUPS = 'library.local_album_musicbrainz_correction_groups';
const LOOSE = 'library.local_track_musicbrainz_corrections';
const RUNS = 'library.musicbrainz_correction_refresh_runs';
export const FLAT_CHANGES = ALBUMS + WRITE_UNDO_SONGS.length + 1;

// `real`: the album with files. The middle block's artist is its artist.
export function createFlatFixture(real) {
  const { token } = real;
  const album = (number) => `Tide ${token} ${number3(number)}`;
  const blocks = BLOCKS.map(({ artist, albums }, index) => ({
    artist: artist ? `${artist} E2E ${token}` : real.artist,
    first: 1 + BLOCKS.slice(0, index).reduce((sum, block) => sum + block.albums, 0),
    albums,
  }));
  return { token, real, album, blocks, loose: { artist: blocks[0].artist, album: `${album(LOOSE_AFTER)}b`, released: 'Stray Signal' } };
}

// Every change as the list names it, in the stored order: by artist, then album title, then track. `realTitle`: what
// the album with files is called.
export function flatOrder({ real, album, blocks, loose }, realTitle = real.album) {
  const rows = blocks.flatMap(({ artist, first, albums }) => Array.from({ length: albums }, (_, index) => (
    { artist, album: album(first + index), released: `Quiet Harbour ${number3(first + index)}` })));
  rows.push(loose, ...WRITE_UNDO_SONGS.map(({ released }) => ({ artist: real.artist, album: realTitle, released })));
  const place = (left, right) => (left < right ? -1 : Number(left > right));
  // Array sort is stable: the songs of an album keep their order.
  return rows.sort((left, right) => place(left.artist, right.artist) || place(left.album, right.album))
    .map((row) => `${row.artist} | ${row.album} | ${row.released}`);
}

const CHANGES = ({ token, blocks }) => `
  select 'flat-${token}::' || lpad(n::text, 3, '0') as key, 'Tide ${token} ' || lpad(n::text, 3, '0') as album,
         'quiet harbour ' || lpad(n::text, 3, '0') as tagged, 'Quiet Harbour ' || lpad(n::text, 3, '0') as released,
         case ${blocks.map(({ artist, first, albums }) => `when n < ${first + albums} then '${artist}'`).join(' ')} end as artist
  from generate_series(1, ${ALBUMS}) n`;

// While the app is stopped: its next start compares the albums. An album's match comes before its song, so the song
// marks the album.
export const seedFlatChanges = (fixture) => runIsolatedSetupStatement(`
insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)
  select md5('group ' || key)::uuid, album, now() from (${CHANGES(fixture)}) changes;
insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, artist_credit, media, refreshed_at)
  select md5('release ' || key)::uuid, md5('group ' || key)::uuid, album, credit,
         jsonb_build_array(jsonb_build_object('position', 1, 'tracks', jsonb_build_array(jsonb_build_object(
           'position', 1, 'title', released, 'artist_credit', credit)))), now()
  from (${CHANGES(fixture)}) changes
  cross join lateral (select jsonb_build_array(jsonb_build_object(
    'name', artist, 'artist_name', artist, 'join_phrase', '')) as credit) credited;
insert into library.local_artists (library_id, artist_key, name, metadata)
  select ${LIBRARY}, name, name, '{}'::jsonb from (values ('${fixture.blocks[0].artist}'), ('${fixture.blocks[2].artist}')) added(name);
insert into library.local_albums (library_id, artist_id, album_key, title, metadata)
  select ${LIBRARY}, (select artists.id from library.local_artists artists
                      where artists.library_id = ${LIBRARY} and artists.name = changes.artist), key, album, '{}'::jsonb
  from (${CHANGES(fixture)}) changes;
insert into library.local_album_musicbrainz_releases (library_id, album_key, state, release_group_mbid, release_mbid,
    matcher_version, observed_at, match_quality, signals)
  select ${LIBRARY}, key, 'release', md5('group ' || key)::uuid, md5('release ' || key)::uuid, 999, now(), 'order_exact',
         array['durations'] from (${CHANGES(fixture)}) changes;
insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, disc_number, track_number, metadata)
  select albums.library_id, albums.id, albums.artist_id, key, tagged, 1, 1, '{}'::jsonb from (${CHANGES(fixture)}) changes
  join library.local_albums albums on albums.library_id = ${LIBRARY} and albums.album_key = key;
insert into library.local_tracks (library_id, artist_id, track_key, title, metadata)
  select artists.library_id, artists.id, 'flat-${fixture.token}::loose', 'stray signal', '{}'::jsonb
  from library.local_artists artists where artists.library_id = ${LIBRARY} and artists.name = '${fixture.loose.artist}';
insert into library.local_track_musicbrainz_matches (library_id, track_id, state, reason, compared_title, compared_artist,
    compared_album, compared_seconds, matcher_version, observed_at)
  select library_id, id, 'review', 'matched', title, '${fixture.loose.artist}', '${fixture.loose.album}', 200, 1, now()
  from library.local_tracks where track_key = 'flat-${fixture.token}::loose';
-- With its names, as the app stores a loose track's change: the one-time fill is complete since the first start.
insert into ${LOOSE} (library_id, track_id, field, state, current_value, proposed_value, sort_title, flat_artist, flat_title)
  select library_id, id, 'title', 'review', title, '${fixture.loose.released}', lower('${fixture.loose.artist} ' || title),
         '${fixture.loose.artist}', '${fixture.loose.album}'
  from library.local_tracks where track_key = 'flat-${fixture.token}::loose';`);

async function waitForAnswer(statement, wanted, what, { timeout = 120000 } = {}) {
  const deadline = Date.now() + timeout;
  for (;;) {
    const answer = await runIsolatedSetupStatement(statement);
    if (answer === wanted) return;
    if (Date.now() > deadline) throw new Error(`Expected ${what}: "${wanted}"; the database holds "${answer}".`);
    await new Promise((resolve) => { setTimeout(resolve, 1000); });
  }
}

// The app has stored every change, all of them under their album's names, the album with files under `realTitle`, and
// its one-time fill is complete: Flat reads the stored order from the next read of the queue on.
export async function waitForFlatOrder({ real }, realTitle = real.album) {
  await waitForAnswer(`
    select concat_ws(', ',
      (select sum(row_count) from ${GROUPS} where section in ('applied', 'review')) || ' album changes',
      (select count(*) from ${LOOSE}) || ' loose',
      (select count(*) from ${GROUPS} where flat_artist is null) + (select count(*) from ${LOOSE} where flat_artist is null)
        || ' without names',
      (select sum(row_count) from ${GROUPS} where flat_title = '${realTitle}' and section in ('applied', 'review')) || ' renamed',
      (select count(*) from ${RUNS} where reason = 'flat-order' and completed_at is not null) || ' fill complete')`,
  `${FLAT_CHANGES - 1} album changes, 1 loose, 0 without names, ${WRITE_UNDO_SONGS.length} renamed, 1 fill complete`,
  'the stored order');
}

// The queue as a library brings it that stored its changes before the order existed: no names and no fill. The app
// fills it with its next pass, which a save starts. A pass still on its way does so at once: then once more.
export async function takeFlatOrderAway() {
  for (let attempt = 0; attempt < 10; attempt += 1) {
    await runIsolatedSetupStatement(`
      update ${GROUPS} set flat_artist = null, flat_title = null, flat_moved_at = null;
      update ${LOOSE} set flat_artist = null, flat_title = null;
      delete from ${RUNS} where reason = 'flat-order';`);
    await new Promise((resolve) => { setTimeout(resolve, 4000); });
    const filled = await runIsolatedSetupStatement(`select count(*) from ${RUNS} where reason = 'flat-order'`);
    if (filled === '0') return;
  }
  throw new Error('The app filled the order each time it was taken away.');
}

export const removeFlatChanges = ({ token, blocks }) => runIsolatedSetupStatement(`
delete from library.local_album_musicbrainz_correction_decisions where starts_with(album_key, 'flat-${token}::');
delete from library.local_album_musicbrainz_corrections where starts_with(album_key, 'flat-${token}::');
delete from library.local_album_musicbrainz_releases where starts_with(album_key, 'flat-${token}::');
-- The loose track's match and change go with it.
delete from library.local_tracks where starts_with(track_key, 'flat-${token}::');
delete from library.local_albums where starts_with(album_key, 'flat-${token}::');
delete from library.local_artists where name in ('${blocks[0].artist}', '${blocks[2].artist}');
delete from integration.musicbrainz_releases where starts_with(title, 'Tide ${token} ');
delete from integration.musicbrainz_release_groups where starts_with(title, 'Tide ${token} ');`);
