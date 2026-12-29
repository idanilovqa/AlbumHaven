import { randomUUID } from 'node:crypto';

import { runIsolatedSetupStatement } from './postgresProjectionFixture.js';

// Albums of one song and no file, each matched to a release of its own whose title for the song differs: every album is
// one automatic change of the Edits Queue. The match is pinned, so the app's own matcher leaves it. The first `long`
// differ in capitals alone, four more in a double space, whose kind stands below.
export const SHIFT_CLICK_SPACING = 4;
const number3 = (number) => String(number).padStart(3, '0');
const LIBRARY = `(select libraries.id from library.libraries libraries
  join app.bootstrap_owners owners on owners.account_id = libraries.owner_account_id
  where owners.owner_key = 'local-bootstrap-owner' and libraries.library_kind = 'local' order by libraries.id limit 1)`;

export function createShiftClickFixture({ long }) {
  // Letters alone. A search ignores spaces, so a digit at the token's end joins the album's number: "…33" and "012"
  // hold "330", and the search for album 330 then lists over a hundred albums, its row below the ones on screen.
  const token = randomUUID().replaceAll('-', '').slice(0, 8)
    .replace(/[0-9]/g, (digit) => 'ghijklmnop'[digit]);
  const album = (number) => `Tide ${token} ${number3(number)}`;
  return {
    token,
    long,
    artist: `Marlow Kite E2E ${token}`,
    capitals: (number) => ({ album: album(number), released: `Quiet Harbour ${number3(number)}` }),
    spacing: (number) => ({ album: album(long + number), released: `North Pier ${number3(long + number)}` }),
    // Beside the given change's album, and after it.
    later: (number) => ({ album: `${album(number)} B`, released: `Late Harbour ${number3(number)}` }),
  };
}

// The seeded albums as rows: key, album, the song's own title and its release's. The token is eight letters.
const CHANGES = ({ token, long }) => `
  select 'shift-${token}::' || lpad(n::text, 3, '0') as key, 'Tide ${token} ' || lpad(n::text, 3, '0') as album,
         case when n <= ${long} then 'quiet harbour ' else 'North  Pier ' end || lpad(n::text, 3, '0') as tagged,
         case when n <= ${long} then 'Quiet Harbour ' else 'North Pier ' end || lpad(n::text, 3, '0') as released
  from generate_series(1, ${long + SHIFT_CLICK_SPACING}) n`;

// Releases, albums, matches and songs of `changes`. An album's match comes before its song, so the song marks the album.
const STORE = ({ artist }, changes) => `
insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)
  select md5('group ' || key)::uuid, album, now() from (${changes}) changes;
insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, artist_credit, media, refreshed_at)
  select md5('release ' || key)::uuid, md5('group ' || key)::uuid, album, credit,
         jsonb_build_array(jsonb_build_object('position', 1, 'tracks', jsonb_build_array(jsonb_build_object(
           'position', 1, 'title', released, 'artist_credit', credit)))), now()
  from (${changes}) changes
  cross join (select '[{"name": "${artist}", "artist_name": "${artist}", "join_phrase": ""}]'::jsonb as credit) credited;
insert into library.local_artists (library_id, artist_key, name, metadata)
  values (${LIBRARY}, '${artist}', '${artist}', '{}'::jsonb) on conflict (library_id, artist_key) do nothing;
insert into library.local_albums (library_id, artist_id, album_key, title, metadata)
  select artists.library_id, artists.id, key, album, '{}'::jsonb from (${changes}) changes
  join library.local_artists artists on artists.library_id = ${LIBRARY} and artists.artist_key = '${artist}';
insert into library.local_album_musicbrainz_releases (library_id, album_key, state, release_group_mbid, release_mbid,
    matcher_version, observed_at, match_quality, signals)
  select ${LIBRARY}, key, 'release', md5('group ' || key)::uuid, md5('release ' || key)::uuid, 999, now(), 'order_exact',
         array['durations'] from (${changes}) changes;
insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, disc_number, track_number, metadata)
  select albums.library_id, albums.id, albums.artist_id, key, tagged, 1, 1, '{}'::jsonb from (${changes}) changes
  join library.local_albums albums on albums.library_id = ${LIBRARY} and albums.album_key = key;`;

// While the app is stopped: its next start compares the albums.
export const seedShiftClickChanges = (fixture) => runIsolatedSetupStatement(STORE(fixture, CHANGES(fixture)));

export async function waitForShiftClickChanges(fixture, { timeout = 120000 } = {}) {
  const wanted = `case ${fixture.long}, spacing ${SHIFT_CLICK_SPACING}`;
  let stored = '';
  const deadline = Date.now() + timeout;
  while (stored !== wanted) {
    if (Date.now() > deadline) throw new Error(`Expected the changes "${wanted}" in the Edits Queue; it holds "${stored}".`);
    stored = await runIsolatedSetupStatement(`
      select string_agg(grouping || ' ' || changes, ', ' order by grouping) from (
        select grouping, sum(row_count) as changes from library.local_album_musicbrainz_correction_groups
        where starts_with(album_key, 'shift-${fixture.token}::') and section = 'applied' group by grouping) kinds`);
    if (stored !== wanted) await new Promise((resolve) => { setTimeout(resolve, 1000); });
  }
}

// A change stored while the queue is open, as the app stores one: another album's stored change under its own names.
export async function addLaterShiftClickChange(fixture, number) {
  const from = `shift-${fixture.token}::${number3(number)}`;
  const { album, released } = fixture.later(number);
  const changes = `select '${from}b' as key, '${album}' as album, '${released.toLowerCase()}' as tagged, '${released}' as released`;
  const added = await runIsolatedSetupStatement(`${STORE(fixture, changes)}
insert into library.local_album_musicbrainz_corrections
  select (jsonb_populate_record(stored, jsonb_build_object('album_key', '${from}b', 'signature', 'later'))).*
  from library.local_album_musicbrainz_corrections stored where stored.album_key = '${from}';
insert into library.local_album_musicbrainz_correction_rows (library_id, album_key, field, disc_number, track_number,
    current_value, proposed_value, kind, mode, applied_at)
  select library_id, '${from}b', field, disc_number, track_number, '${released.toLowerCase()}', '${released}', kind, mode, now()
  from library.local_album_musicbrainz_correction_rows where album_key = '${from}';
insert into library.local_album_musicbrainz_correction_groups
  select (jsonb_populate_record(stored, jsonb_build_object('album_key', '${from}b', 'sort_title', '${album.toLowerCase()}'))).*
  from library.local_album_musicbrainz_correction_groups stored where stored.album_key = '${from}';
select count(*) from library.local_album_musicbrainz_correction_rows where album_key = '${from}b';`);
  if (added !== '1') throw new Error(`Expected one later change; stored ${added || 'none'}.`);
}

// The later change is stored here without the text a search reads; the app writes it when it next compares the album.
// A search sent before that cannot list the change, and the page does not send its search again by itself.
export async function waitForLaterShiftClickChangeSearchable(fixture, number, { timeout = 60000 } = {}) {
  const key = `shift-${fixture.token}::${number3(number)}b`;
  const deadline = Date.now() + timeout;
  for (;;) {
    const state = await runIsolatedSetupStatement(`
      select coalesce(string_agg(case when search_text is null then 'no search text' else 'searchable' end, ', '), 'no row')
      from library.local_album_musicbrainz_correction_rows where album_key = '${key}'`);
    if (state === 'searchable') return;
    if (Date.now() > deadline) throw new Error(`Expected the later change to be searchable; its row has: ${state}.`);
    await new Promise((resolve) => { setTimeout(resolve, 250); });
  }
}

// What the library holds of one album's change, for a failure's message: its rows with their search text and decision.
export const describeShiftClickChange = (fixture, album) => runIsolatedSetupStatement(`
  select coalesce(string_agg(stored.kind || ' ' || stored.field || ': search text ' || coalesce(stored.search_text, 'none')
      || ', decision ' || coalesce((select string_agg(decided.decision, '+')
        from library.local_album_musicbrainz_correction_decisions decided
        where decided.library_id = stored.library_id and decided.album_key = stored.album_key
          and decided.field = stored.field), 'none'), ' | '), 'no row')
  from library.local_album_musicbrainz_correction_rows stored
  where starts_with(stored.album_key, 'shift-${fixture.token}::')
    and stored.album_key in (select albums.album_key from library.local_albums albums where albums.title = '${album}')`);

export async function countShiftClickUndone({ token }) {
  return Number(await runIsolatedSetupStatement(`
    select count(*) from library.local_album_musicbrainz_correction_decisions
    where starts_with(album_key, 'shift-${token}::') and decision = 'undone'`));
}

export const removeShiftClickFixture = ({ token }) => runIsolatedSetupStatement(`
delete from library.local_album_musicbrainz_correction_decisions where starts_with(album_key, 'shift-${token}::');
delete from library.local_album_musicbrainz_corrections where starts_with(album_key, 'shift-${token}::');
delete from library.local_album_musicbrainz_releases where starts_with(album_key, 'shift-${token}::');
delete from library.local_tracks where starts_with(track_key, 'shift-${token}::');
delete from library.local_albums where starts_with(album_key, 'shift-${token}::');
-- The changes went with their albums, the queue's groups with the corrections above.
delete from library.local_artists where artist_key = 'Marlow Kite E2E ${token}';
delete from integration.musicbrainz_releases where starts_with(title, 'Tide ${token} ');
delete from integration.musicbrainz_release_groups where starts_with(title, 'Tide ${token} ');`);
