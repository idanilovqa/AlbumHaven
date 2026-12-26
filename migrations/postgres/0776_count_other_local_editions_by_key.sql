-- depends on: 0766_flag_albums_with_another_local_edition.sql
-- MusicBrainz Delivery 2: whether the library holds another edition of an album (0766), read by key at any library size.
--
-- Postgres takes 1,000 rows for what a set-returning function gives and does not look into one that is security
-- definer. It so read every album of the library to join the one or two editions of an album, and could read every song.
-- Both functions say what they give now, and each album, release and song is a read of its own by its key. The rule
-- and its answers are those of 0766; nothing is counted again.
-- Rollback: the function body of 0766, and "rows 1000" on the two functions.

alter function library.local_album_certain_release(bigint, text) rows 1;
alter function library.local_album_edition_partners(bigint, bigint, bigint, text, uuid) rows 2;

create or replace function library.local_album_has_other_edition(p_album_id bigint)
returns boolean
language sql stable security definer set search_path = pg_catalog as $$
  with own as materialized (
    select albums.id, albums.library_id, albums.artist_id, albums.title,
           lower(btrim(coalesce(albums.metadata ->> 'edition', ''))) as edition,
           certain.release_group_mbid, certain.release_mbid
    from library.local_albums albums
    left join lateral library.local_album_certain_release(albums.library_id, albums.album_key) certain on true
    where albums.id = p_album_id
  ), judged as (
    select own.id as partner_id, true as is_edition from own
    union all
    select albums.id,
           case when own.release_mbid is not null and certain.release_mbid is not null
                then own.release_group_mbid = certain.release_group_mbid and own.release_mbid <> certain.release_mbid
                else albums.artist_id = own.artist_id and lower(btrim(albums.title)) = lower(btrim(own.title))
                     and lower(btrim(coalesce(albums.metadata ->> 'edition', ''))) <> own.edition end
    from own
    cross join lateral library.local_album_edition_partners(
      own.library_id, own.id, own.artist_id, own.title, own.release_group_mbid) partner(id)
    -- "offset 0": a read for each partner, never a join of the library's albums.
    cross join lateral (
      select keyed.id, keyed.library_id, keyed.album_key, keyed.artist_id, keyed.title, keyed.metadata
      from library.local_albums keyed where keyed.id = partner.id offset 0
    ) albums
    left join lateral library.local_album_certain_release(albums.library_id, albums.album_key) certain on true
  ), present as (
    select judged.partner_id from judged
    -- An album with a song to play. A scalar read has no plan but this one, for each album and each song.
    where judged.is_edition and coalesce((
      select true from library.local_tracks tracks
      where tracks.album_id = judged.partner_id
        and (coalesce((select true from library.local_track_files files
                       where files.track_id = tracks.id and files.scan_cache_stale is false limit 1), false)
             or coalesce((select true from library.cue_track_segments segments
                          where segments.track_id = tracks.id limit 1), false))
      limit 1), false)
  )
  select count(*) > 1 and bool_or(present.partner_id = p_album_id) from present
$$;
revoke all on function library.local_album_has_other_edition(bigint) from public;
