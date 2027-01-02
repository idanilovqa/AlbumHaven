// MusicBrainz genres for the genre pill cases (a card's first genre and the number of the others, genre-like
// tags shown only when a stored class says so), seeded into the run's own isolated database. The functional-core
// release has no MusicBrainz data and is never changed: every row here is owned by the "Genre Pills Fixture" title,
// its md5-derived identifier or the "genre pills fixture" tag prefix, and removed afterwards, even on failure.
import { executeFixtureSql, FIXTURE_LIBRARY_SQL } from './seriesTreeFixture.js';

const PREFIX = 'Genre Pills Fixture';
const TAG_PREFIX = 'genre pills fixture';
export const GENRE_PILLS_ARTIST = 'Functional Balance Artist 03';
// The first album's genres, most votes first, then the tags: one classed as a genre (shown last, by its votes), one
// mood and one never classified (neither shown).
// Some are stored with capitals: their labels read in lower case all the same.
const STORED_MANY_GENRES = ['Art Rock', 'Progressive Rock', 'symphonic rock', 'jazz fusion', 'krautrock',
  'space rock', 'psychedelic rock'];
const asLabels = (names) => names.map((name) => name.toLowerCase());
export const MANY_GENRES = asLabels(STORED_MANY_GENRES);
export const GENRE_TAG = `${TAG_PREFIX} neo-prog`;
export const MOOD_TAG = `${TAG_PREFIX} wistful`;
export const UNCLASSIFIED_TAG = `${TAG_PREFIX} seen live`;
export const ONE_GENRE = ['art rock'];
// Short enough to stand together on the line of a desktop's Album Details header.
export const STORED_SIX_SHORT_GENRES = ['IDM', 'Folk', 'Pop Rock', 'ambient', 'soul', 'indie pop'];
export const SIX_SHORT_GENRES = asLabels(STORED_SIX_SHORT_GENRES);

const sql = (value) => `'${String(value).replaceAll("'", "''")}'`;

export async function removeGenrePillsFixture() {
  await executeFixtureSql(`
    delete from library.local_album_musicbrainz_releases decisions
    using integration.musicbrainz_release_groups groups
    where decisions.release_group_mbid = groups.mbid and groups.title like '${PREFIX} %';
    delete from integration.musicbrainz_release_groups where title like '${PREFIX} %';
    delete from integration.musicbrainz_tag_classes where tag_normalized like '${TAG_PREFIX} %';`);
}

// Decides the artist's first two albums (by title) on release groups: the first with every genre and tag above, the
// second with one genre. With firstGenres the first album has these and no tag. Returns their titles, the first album's
// as "many".
export async function seedGenrePillsFixture({ firstGenres } = {}) {
  await removeGenrePillsFixture();
  const genres = (names) => JSON.stringify(names.map((name, index) => ({ name, count: 20 - index })));
  const tags = firstGenres ? '[]' : JSON.stringify([{ name: GENRE_TAG, count: 2 }, { name: MOOD_TAG, count: 9 }, { name: UNCLASSIFIED_TAG, count: 8 }]);
  const titles = await executeFixtureSql(`
    with picked as (
      select albums.album_key, albums.title, row_number() over (order by albums.title, albums.album_key) as n
      from library.local_albums albums
      join library.local_artists artists on artists.id = albums.artist_id
      where albums.library_id = (${FIXTURE_LIBRARY_SQL}) and artists.name = ${sql(GENRE_PILLS_ARTIST)}
        and exists (select 1 from library.local_tracks tracks where tracks.album_id = albums.id)
      order by albums.title, albums.album_key limit 2
    ), groups as (
      insert into integration.musicbrainz_release_groups (mbid, title, genres, tags, refreshed_at)
      select md5('genre-pills-rg-' || album_key)::uuid, '${PREFIX} ' || n,
             case when n = 1 then ${sql(genres(firstGenres || STORED_MANY_GENRES))} else ${sql(genres(ONE_GENRE))} end::jsonb,
             case when n = 1 then ${sql(tags)} else '[]' end::jsonb, now()
      from picked returning mbid
    ), decisions as (
      insert into library.local_album_musicbrainz_releases (library_id, album_key, state, release_group_mbid,
        decision_source, matcher_version, observed_at)
      select (${FIXTURE_LIBRARY_SQL}), album_key, 'release_group', md5('genre-pills-rg-' || album_key)::uuid,
             'automatic', 2, now()
      from picked where (select count(*) from groups) = 2
      returning album_key
    )
    select string_agg(picked.title, E'\\n' order by picked.n) from picked
    where (select count(*) from decisions) = 2`);
  // The genre tag's and the mood's reviewed classes; the third tag stays as the release-group write classed it.
  await executeFixtureSql(`
    insert into integration.musicbrainz_tag_classes (tag_normalized, computed_class, reviewed_class, classified_at)
    values (${sql(GENRE_TAG)}, 'unclassified', 'genre', now()), (${sql(MOOD_TAG)}, 'unclassified', 'mood', now())
    on conflict (tag_normalized) do update set reviewed_class = excluded.reviewed_class`);
  const [many, one] = String(titles || '').split(/\r?\n/);
  if (!many || !one) throw new Error(`${GENRE_PILLS_ARTIST} has fewer than two albums to seed.`);
  return { many, one };
}
