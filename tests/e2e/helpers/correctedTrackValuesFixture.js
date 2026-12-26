// Applied MusicBrainz data corrections on three tracks of one fixture album, for the cases that read a corrected
// title and a corrected artist in Album Details, seeded into the run's own isolated database. The functional-core
// release has no corrections and is never changed: every row here is a correction row of the one chosen album, and
// removed afterwards, even on failure.
import { executeFixtureSql, FIXTURE_LIBRARY_SQL } from './seriesTreeFixture.js';

export const CORRECTED_VALUES_ARTIST = 'Functional Balance Artist 03';
export const OUTSIDE_GUEST = 'Mira Halden';

const sql = (value) => `'${String(value).replaceAll("'", "''")}'`;
const SEEDED = `correction.current_value like 'corrected-values-fixture:%'`;

export async function removeCorrectedTrackValuesFixture() {
  await executeFixtureSql(`
    update library.local_tracks tracks set corrected_title = null, corrected_artist = null
    from library.local_albums albums
    where albums.id = tracks.album_id and exists (
      select 1 from library.local_album_musicbrainz_correction_rows correction
      where correction.library_id = albums.library_id and correction.album_key = albums.album_key and ${SEEDED});
    delete from library.local_album_musicbrainz_correction_rows correction where ${SEEDED};`);
}

// Stores what a matching run leaves for the artist's first single-disc album of three or more numbered tracks:
//   1. a title whose correction differs from the tag by accents alone (applied by itself);
//   2. an artist whose correction adds a guest that has a gallery in the library;
//   3. an artist whose correction names that guest and a name the library does not hold.
// Returns the album, each track's tag title, the accented title shown for the first, and the guest's name.
export async function seedCorrectedTrackValuesFixture() {
  await removeCorrectedTrackValuesFixture();
  const lines = await executeFixtureSql(`
    with album as (
      select albums.id, albums.library_id, albums.album_key, albums.title, artists.name as artist
      from library.local_albums albums
      join library.local_artists artists on artists.id = albums.artist_id
      where albums.library_id = (${FIXTURE_LIBRARY_SQL}) and artists.name = ${sql(CORRECTED_VALUES_ARTIST)}
        and not exists (select 1 from library.local_album_musicbrainz_correction_rows stored
                        where stored.library_id = albums.library_id and stored.album_key = albums.album_key)
        -- One disc, every track numbered once and titled apart: a row is found by its number and by its title.
        and (select count(*) >= 3 and count(*) = count(distinct tracks.track_number)
                    and count(*) = count(distinct lower(tracks.title))
                    and bool_and(tracks.track_number > 0 and coalesce(tracks.disc_number, 0) in (0, 1)
                                 and tracks.title ~ '[aeiou]')
             from library.local_tracks tracks where tracks.album_id = albums.id)
        and not exists (select 1 from library.local_tracks one join library.local_tracks other
                          on other.album_id = one.album_id and other.id <> one.id
                         and position(lower(one.title) in lower(other.title)) > 0
                        where one.album_id = albums.id)
      order by albums.title, albums.album_key limit 1
    ), guest as (
      -- Another artist with a gallery of its own, whose name a credit line keeps in one piece.
      select artists.name from library.local_artists artists, album
      where artists.library_id = album.library_id and artists.name <> album.artist
        and artists.name !~ '[/;,&]' and artists.name !~* '\\m(feat|featuring|with)\\M'
        and exists (select 1 from library.local_albums owned where owned.artist_id = artists.id)
      order by artists.name limit 1
    ), tracks as (
      select tracks.id, tracks.title, tracks.track_number, coalesce(nullif(tracks.disc_number, 0), 1) as disc,
             translate(tracks.title, 'aeiouAEIOU', 'áéíóúÁÉÍÓÚ') as accented,
             row_number() over (order by tracks.track_number) as n
      from library.local_tracks tracks join album on album.id = tracks.album_id
    ), stored as (
      insert into library.local_album_musicbrainz_correction_rows
        (library_id, album_key, field, disc_number, track_number, current_value, proposed_value, kind, mode)
      select album.library_id, album.album_key, case tracks.n when 1 then 'title' else 'artist' end, tracks.disc,
             tracks.track_number, 'corrected-values-fixture:' || tracks.n,
             case tracks.n when 1 then tracks.accented
                           when 2 then album.artist || ' feat. ' || guest.name
                           else guest.name || '; ' || ${sql(OUTSIDE_GUEST)} end,
             case tracks.n when 1 then 'accents' else 'track_artist_joined' end, 'auto'
      from album cross join guest join tracks on tracks.n <= 3
      returning track_number, field, proposed_value
    ), shown as (
      -- The values search and the gallery lookup read beside the tags, as the corrections' own refresh writes them.
      update library.local_tracks tracks
      set corrected_title = case when stored.field = 'title' then stored.proposed_value end,
          corrected_artist = case when stored.field = 'artist' then stored.proposed_value end
      from stored, album
      where tracks.album_id = album.id and tracks.track_number = stored.track_number
      returning tracks.id
    )
    select album.title || E'\\n' || guest.name || E'\\n'
           || (select string_agg(tracks.title, E'\\n' order by tracks.n) from tracks where tracks.n <= 3)
           || E'\\n' || (select tracks.accented from tracks where tracks.n = 1)
    from album cross join guest where (select count(*) from shown) = 3`);
  const [album, guest, accentTag, guestTrack, twoNamesTrack, accented] = String(lines || '').split(/\r?\n/);
  if (!album || !accented || accented === accentTag) {
    throw new Error(`${CORRECTED_VALUES_ARTIST} has no single-disc album of three numbered tracks to seed.`);
  }
  return { album, guest, accentTag, accented, guestTrack, twoNamesTrack };
}
