// One fixture artist all of whose albums are shown under another name: each album has a release chosen by hand whose
// credit names "Lanternfall", the change of its album artist approved and shown, and no MusicBrainz artist of its own
// (no album identity; its release decision names no artist). The tag artist itself is left without a match, so nothing
// ties the artist or its albums to a MusicBrainz artist id. Seeded into the run's own isolated database; every row
// belongs to the tag artist's albums or to the "credited otherwise" releases, and is removed afterwards.
import { CORRECTED_VALUES_ARTIST } from './correctedTrackValuesFixture.js';
import { executeFixtureSql, FIXTURE_LIBRARY_SQL } from './seriesTreeFixture.js';

export const CREDITED_OTHERWISE = {
  tagArtist: CORRECTED_VALUES_ARTIST,
  credited: 'Lanternfall',
};

const sql = (value) => `'${String(value).replaceAll("'", "''")}'`;
const mbid = (part, key) => `md5('credited-otherwise-fixture-${part}-' || ${key})::uuid`;
const ARTIST_MBID = "md5('credited-otherwise-fixture-artist')::uuid";
const MATCH_NOTE = 'E2E credited otherwise fixture';
// Of a matcher newer than any: no worker looks for another release, or another answer about the artist.
const SEEDED_MATCHER_VERSION = 999;
const OF_SEEDED_ALBUM = (row) => `exists (
  select 1 from library.local_album_musicbrainz_releases decided
  where decided.library_id = ${row}.library_id and decided.album_key = ${row}.album_key
    and decided.release_mbid = ${mbid('release', 'decided.album_key')})`;

export async function removeCreditedOtherwiseArtistFixture() {
  await executeFixtureSql(`
    update library.local_albums albums set corrected_album_artist = null where ${OF_SEEDED_ALBUM('albums')};
    delete from library.local_album_musicbrainz_correction_rows correction where ${OF_SEEDED_ALBUM('correction')};
    delete from library.local_album_musicbrainz_correction_decisions decision where ${OF_SEEDED_ALBUM('decision')};
    delete from library.local_album_musicbrainz_corrections stored where ${OF_SEEDED_ALBUM('stored')};
    delete from library.local_artist_musicbrainz_matches where evidence_summary = ${sql(MATCH_NOTE)};
    with seeded as (
      delete from library.local_album_musicbrainz_releases decided
      where decided.release_mbid = ${mbid('release', 'decided.album_key')}
      returning decided.release_mbid, decided.release_group_mbid
    ), releases as (
      delete from integration.musicbrainz_releases where mbid in (select release_mbid from seeded) returning mbid
    )
    delete from integration.musicbrainz_release_groups
    where mbid in (select release_group_mbid from seeded);
    delete from integration.musicbrainz_artists where mbid = ${ARTIST_MBID};`);
}

// Every album of the tag artist. Returns how many albums were seeded and one album's title.
export async function seedCreditedOtherwiseArtistFixture() {
  await removeCreditedOtherwiseArtistFixture();
  const { credited, tagArtist } = CREDITED_OTHERWISE;
  const lines = await executeFixtureSql(`
    with artist as (
      select artists.id, artists.library_id, artists.name
      from library.local_artists artists
      where artists.library_id = (${FIXTURE_LIBRARY_SQL}) and artists.name = ${sql(tagArtist)}
        and not exists (select 1 from library.local_artist_musicbrainz_matches matches
                        where matches.library_id = artists.library_id and matches.local_artist_id = artists.id
                          and matches.state = 'matched')
      order by artists.id limit 1
    ), albums as (
      select albums.id, albums.library_id, albums.album_key, albums.title,
             coalesce(nullif(btrim(albums.metadata ->> 'album_artist'), ''), artist.name) as tag
      from library.local_albums albums join artist on artist.id = albums.artist_id
      where not exists (select 1 from library.local_album_musicbrainz_releases decided
                        where decided.library_id = albums.library_id and decided.album_key = albums.album_key)
        and not exists (select 1 from library.local_album_artist_identities identity
                        where identity.library_id = albums.library_id and identity.album_key = albums.album_key)
    ), unmatched as (
      insert into library.local_artist_musicbrainz_matches (library_id, local_artist_id, artist_mbid, state,
        decision_source, confidence, evidence_summary, selected_at, matcher_version)
      select artist.library_id, artist.id, null, 'not_found', 'manual', 1, ${sql(MATCH_NOTE)}, now(), ${SEEDED_MATCHER_VERSION}
      from artist
      on conflict (library_id, local_artist_id) do update set artist_mbid = null, state = excluded.state,
        decision_source = excluded.decision_source, evidence_summary = excluded.evidence_summary,
        matcher_version = excluded.matcher_version
      returning local_artist_id
    ), credited_artist as (
      insert into integration.musicbrainz_artists (mbid, canonical_name, sort_name, refreshed_at)
      values (${ARTIST_MBID}, ${sql(credited)}, ${sql(credited)}, now()) returning mbid
    ), credit as (
      select jsonb_build_array(jsonb_build_object('name', ${sql(credited)}, 'artist_name', ${sql(credited)},
        'join_phrase', '', 'artist_mbid', credited_artist.mbid::text)) as of from credited_artist
    ), groups as (
      insert into integration.musicbrainz_release_groups (mbid, title, primary_type, refreshed_at)
      select ${mbid('group', 'albums.album_key')}, albums.title, 'Album', now() from albums returning mbid
    ), releases as (
      insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, artist_credit, media, refreshed_at)
      select ${mbid('release', 'albums.album_key')}, ${mbid('group', 'albums.album_key')}, albums.title, credit.of,
             jsonb_build_array(jsonb_build_object('position', 1, 'format', 'CD', 'tracks', coalesce((
               select jsonb_agg(jsonb_build_object('position', tracks.track_number, 'title', tracks.title,
                        'length', (tracks.duration_seconds * 1000)::bigint, 'artist_credit', credit.of)
                      order by tracks.track_number)
               from library.local_tracks tracks where tracks.album_id = albums.id), '[]'::jsonb))), now()
      from albums cross join credit where (select count(*) from groups) > 0
      returning mbid
    ), decisions as (
      insert into library.local_album_musicbrainz_releases (library_id, album_key, state, release_group_mbid,
        release_mbid, match_quality, decision_source, matcher_version, observed_at)
      select albums.library_id, albums.album_key, 'release', ${mbid('group', 'albums.album_key')},
             ${mbid('release', 'albums.album_key')}, 'order_exact', 'manual', ${SEEDED_MATCHER_VERSION}, now()
      from albums where (select count(*) from releases) > 0 returning album_key
    ), stored as (
      insert into library.local_album_musicbrainz_correction_rows
        (library_id, album_key, field, disc_number, track_number, current_value, proposed_value, kind, mode)
      select albums.library_id, albums.album_key, 'album_artist', 0, 0, albums.tag, ${sql(credited)},
             'album_artist_renamed', 'review'
      from albums where (select count(*) from decisions) > 0 returning id
    ), approved as (
      insert into library.local_album_musicbrainz_correction_decisions
        (library_id, album_key, field, disc_number, track_number, current_value, proposed_value, decision, decided_at)
      select albums.library_id, albums.album_key, 'album_artist', 0, 0, albums.tag, ${sql(credited)}, 'approved', now()
      from albums returning field
    ), shown as (
      update library.local_albums shown_albums set corrected_album_artist = ${sql(credited)}
      from albums where shown_albums.id = albums.id returning shown_albums.id
    )
    select (select count(*) from albums) || E'\\n' || (select min(albums.title) from albums)
    from artist
    where (select count(*) from unmatched) = 1
      and (select count(*) from albums) > 0
      and (select count(*) from albums) = (select count(*) from library.local_albums every where every.artist_id = artist.id)
      and (select count(*) from decisions) = (select count(*) from albums)
      and (select count(*) from stored) = (select count(*) from albums)
      and (select count(*) from approved) = (select count(*) from albums)
      and (select count(*) from shown) = (select count(*) from albums)`);
  const [count, title] = String(lines || '').split(/\r?\n/);
  if (!Number(count) || !title) {
    throw new Error(`${tagArtist} is matched to a MusicBrainz artist, or has an album with a release or an artist of its own: nothing to seed.`);
  }
  return { albums: Number(count), title };
}
