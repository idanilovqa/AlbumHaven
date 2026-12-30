// One fixture album whose artist, title and first song MusicBrainz writes in their own script, the changes approved and
// shown beside the Latin tags, seeded into the run's own isolated database. Every row here belongs to the one chosen
// album or to the "Original Script Fixture" release and artist, and is removed afterwards, even on failure.
import { CORRECTED_VALUES_ARTIST } from './correctedTrackValuesFixture.js';
import { executeFixtureSql, FIXTURE_LIBRARY_SQL } from './seriesTreeFixture.js';

export const ORIGINAL_SCRIPT = {
  tagArtist: CORRECTED_VALUES_ARTIST,
  artist: '門番の灯',
  // Kana titles, spelled as the installed romaji library reads them; its word division is its own.
  title: 'よあけのうた',
  titleLatin: 'Yo ake no uta',
  // As a person writes the same title.
  titleTyped: 'yoake no uta',
  song: 'ゆきのよる',
  songLatin: 'Yuki no yoru',
};

const sql = (value) => `'${String(value).replaceAll("'", "''")}'`;
// As ASCII: an argument to psql on Windows is read in the ANSI code page, not as UTF-8.
const script = (value) => `convert_from(decode('${Buffer.from(value).toString('base64')}', 'base64'), 'UTF8')`;
const mbid = (part) => `md5('original-script-fixture-${part}')::uuid`;
const OF_SEEDED_ALBUM = (row) => `exists (
  select 1 from library.local_album_musicbrainz_releases decided
  where decided.release_group_mbid = ${mbid('group')} and decided.library_id = ${row}.library_id
    and decided.album_key = ${row}.album_key)`;

export async function removeOriginalScriptAlbumFixture() {
  await executeFixtureSql(`
    update library.local_tracks tracks set corrected_title = null from library.local_albums albums
    where albums.id = tracks.album_id and ${OF_SEEDED_ALBUM('albums')};
    delete from library.local_album_latin_titles latin using library.local_albums albums
    where albums.id = latin.album_id and ${OF_SEEDED_ALBUM('albums')};
    update library.local_albums albums set corrected_title = null, corrected_album_artist = null
    where ${OF_SEEDED_ALBUM('albums')};
    delete from library.local_album_musicbrainz_correction_rows correction where ${OF_SEEDED_ALBUM('correction')};
    delete from library.local_album_musicbrainz_correction_decisions decision where ${OF_SEEDED_ALBUM('decision')};
    delete from library.local_album_musicbrainz_corrections stored where ${OF_SEEDED_ALBUM('stored')};
    delete from library.local_album_artist_identities where artist_mbid = ${mbid('artist')};
    delete from library.local_album_musicbrainz_releases where release_group_mbid = ${mbid('group')};
    delete from integration.musicbrainz_release_transliterations where release_mbid = ${mbid('release')};
    delete from integration.musicbrainz_releases where mbid = ${mbid('release')};
    delete from integration.musicbrainz_release_groups where mbid = ${mbid('group')};
    delete from integration.musicbrainz_artists where mbid = ${mbid('artist')};`);
}

// Of a matcher newer than any: the running workers look for the titles' readings, never for another release.
const SEEDED_MATCHER_VERSION = 999;

// The tag artist's first album of numbered tracks on one disc. Its release is a choice by hand, which no worker changes.
// MusicBrainz knows the artist by the tag too. The changes are approved, so the application's own comparison, at any
// time, finds and shows the same ones. Returns the tags.
export async function seedOriginalScriptAlbumFixture() {
  await removeOriginalScriptAlbumFixture();
  const { artist, title, song, tagArtist } = ORIGINAL_SCRIPT;
  const lines = await executeFixtureSql(`
    with album as (
      select albums.id, albums.library_id, albums.album_key, albums.title
      from library.local_albums albums join library.local_artists artists on artists.id = albums.artist_id
      where albums.library_id = (${FIXTURE_LIBRARY_SQL}) and artists.name = ${sql(tagArtist)}
        and not exists (select 1 from library.local_album_musicbrainz_releases decided
                        where decided.library_id = albums.library_id and decided.album_key = albums.album_key)
        and (select count(*) >= 3 and count(*) = count(distinct tracks.track_number)
                    and bool_and(tracks.track_number > 0 and coalesce(tracks.disc_number, 0) in (0, 1))
             from library.local_tracks tracks where tracks.album_id = albums.id)
      order by albums.title, albums.album_key limit 1
    ), tracks as (
      select tracks.id, tracks.title, tracks.track_number, tracks.duration_seconds,
             coalesce(nullif(tracks.disc_number, 0), 1) as disc,
             row_number() over (order by tracks.track_number) as n
      from library.local_tracks tracks join album on album.id = tracks.album_id
    ), artists as (
      insert into integration.musicbrainz_artists (mbid, canonical_name, sort_name, refreshed_at)
      values (${mbid('artist')}, ${script(artist)}, ${sql(tagArtist)}, now()) returning mbid
    ), groups as (
      insert into integration.musicbrainz_release_groups (mbid, title, primary_type, refreshed_at)
      values (${mbid('group')}, ${script(title)}, 'Album', now()) returning mbid
    ), releases as (
      insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, artist_credit, media, refreshed_at)
      select ${mbid('release')}, groups.mbid, ${script(title)}, credit.of,
             jsonb_build_array(jsonb_build_object('position', 1, 'format', 'CD', 'tracks', (
               select jsonb_agg(jsonb_build_object(
                        'position', tracks.track_number,
                        'title', case tracks.n when 1 then ${script(song)} else tracks.title end,
                        'length', (tracks.duration_seconds * 1000)::bigint, 'artist_credit', credit.of)
                      order by tracks.track_number) from tracks))), now()
      from groups cross join artists cross join lateral (select jsonb_build_array(jsonb_build_object(
        'name', ${script(artist)}, 'artist_name', ${script(artist)}, 'join_phrase', '',
        'artist_mbid', artists.mbid::text)) as of) credit
      returning mbid, release_group_mbid
    ), decisions as (
      insert into library.local_album_musicbrainz_releases (library_id, album_key, state, release_group_mbid,
        release_mbid, match_quality, decision_source, matcher_version, observed_at)
      select album.library_id, album.album_key, 'release', releases.release_group_mbid, releases.mbid,
             'order_exact', 'manual', ${SEEDED_MATCHER_VERSION}, now()
      from album cross join releases returning album_key
    ), identities as (
      insert into library.local_album_artist_identities (library_id, album_key, artist_mbid, tag_differs, matcher_version)
      select album.library_id, album.album_key, artists.mbid, true, ${SEEDED_MATCHER_VERSION}
      from album cross join artists returning album_key
    ), changes as (
      select 'album_artist' as field, 0 as disc, 0 as track, ${sql(tagArtist)} as tag, ${script(artist)} as shown,
             'album_artist_renamed' as kind
      union all select 'album', 0, 0, album.title, ${script(title)}, 'album_title' from album
      union all select 'title', tracks.disc, tracks.track_number, tracks.title, ${script(song)}, 'track_title'
      from tracks where tracks.n = 1
    ), stored as (
      insert into library.local_album_musicbrainz_correction_rows
        (library_id, album_key, field, disc_number, track_number, current_value, proposed_value, kind, mode)
      select album.library_id, album.album_key, changes.field, changes.disc, changes.track, changes.tag, changes.shown,
             changes.kind, 'review'
      from album cross join changes where (select count(*) from decisions) = 1 returning id
    ), approved as (
      insert into library.local_album_musicbrainz_correction_decisions
        (library_id, album_key, field, disc_number, track_number, current_value, proposed_value, decision, decided_at)
      select album.library_id, album.album_key, changes.field, changes.disc, changes.track, changes.tag, changes.shown,
             'approved', now()
      from album cross join changes returning field
    ), shown_album as (
      update library.local_albums albums
      set corrected_title = ${script(title)}, corrected_album_artist = ${script(artist)}
      from album where albums.id = album.id returning albums.id
    ), shown_song as (
      update library.local_tracks songs set corrected_title = ${script(song)}
      from tracks where songs.id = tracks.id and tracks.n = 1 returning songs.id
    )
    select album.title || E'\\n' || (select tracks.title from tracks where tracks.n = 1)
    from album where (select count(*) from stored) = 3 and (select count(*) from approved) = 3
      and (select count(*) from identities) = 1 and (select count(*) from shown_album) = 1
      and (select count(*) from shown_song) = 1`);
  const [tagTitle, tagSong] = String(lines || '').split(/\r?\n/);
  if (!tagTitle || !tagSong) throw new Error(`${tagArtist} has no single-disc album of numbered tracks to seed.`);
  return { tagTitle, tagSong };
}
