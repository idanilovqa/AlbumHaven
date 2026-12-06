-- depends on: 0295_keep_loose_track_rows.sql
-- 0352_loose_tracks_treat_blank_file_album_as_missing.sql
--
-- INT-039 (owner ruling 2026-12-05, "Album only"): a numbered track whose Album tag is blank, while its folder
-- siblings name the album, belongs to that album only. It leaves Loose Tracks; Problematic Files still lists it
-- as "Missing album".
--
-- library.loose_track_qualifies (0295) chose the first of the file album, the track album and the album title
-- with coalesce. A blank tag is stored as an empty string, not null, so coalesce stopped at it and the album
-- the track was inferred into was never consulted. Blank values now count as missing.
--
-- Signature, volatility and grants are unchanged, and no index uses the function, so replacing it is safe.

create or replace function library.loose_track_qualifies(
  file_album text, track_album text, album_title text, file_metadata jsonb,
  override_exception_type text, override_payload jsonb
)
returns boolean language sql immutable parallel safe set search_path = pg_catalog as $$
  select (
      lower(coalesce(nullif(btrim(file_album), ''), nullif(btrim(track_album), ''), nullif(btrim(album_title), ''), ''))
        in ('', 'unknown', 'unknown artist', 'unknown album', 'none', 'null')
      or lower(coalesce(nullif(btrim(file_album), ''), nullif(btrim(track_album), ''), nullif(btrim(album_title), ''), ''))
        ~ '^[!\-\s\[\(]*non[\s\-_]*album(?:\y.*)?$'
    )
    or nullif(file_metadata #>> '{scan_cache,file_entry,local_album_membership_problem}', '') is not null
    or override_exception_type is not null
    or (
      not coalesce(override_payload ? 'exception_type', false)
      and lower(btrim(coalesce(file_metadata #>> '{scan_cache,file_entry,exception_type}', '')))
        in ('interview', 'non-album rarity', 'non album rarity', 'custom collection')
    );
$$;

-- The tracks whose answer this changes: a blank stored file album, but a named track album or album title.
-- Marking them lets the Loose Tracks store's journaled drain re-evaluate exactly these, in its own batches;
-- nothing is rebuilt here or at start-up. Each mark is one row per track (the store's primary key).
insert into library.non_album_track_marks (library_id, track_id, marked_xid)
select distinct tracks.library_id, tracks.id, pg_current_xact_id()
from library.local_track_files files
join library.local_tracks tracks on tracks.id = files.track_id
left join library.local_albums albums on albums.id = tracks.album_id
where files.scan_file_album is not null
  and btrim(files.scan_file_album) = ''
  and coalesce(nullif(btrim(tracks.metadata ->> 'album'), ''), nullif(btrim(albums.title), '')) is not null
on conflict (library_id, track_id) do update set marked_xid = excluded.marked_xid
  where library.non_album_track_marks.marked_xid is distinct from excluded.marked_xid;
