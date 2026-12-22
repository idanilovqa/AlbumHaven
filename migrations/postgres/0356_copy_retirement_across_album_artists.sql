-- depends on: 0345_fold_accents_in_copy_retirement.sql
-- Owner (2026-12-07): "Delete this copy" works across album artists, for exactly the copies the duplicate rule
-- joins. library.retire_confirmed_duplicate_copy_files (0180, 0345) deleted only when every selected and survivor
-- generation had one (album artist, title). It now needs one folded title, and album artists that are one, or
-- where every two of them are joined: one's album artist is the other's single track artist (a band's album with
-- its singer on every track, and the singer's own copy), or the two artists are linked in the stored Artist
-- Family (either direction, either store the Gallery reads, never the legacy folder-derived links). Everything
-- else is 0345's body unchanged: exact physical generations, the inventory publication lock, row locks, and
-- deletion only when every generation is matched. The family check reads the links of the locked albums'
-- artists by their artist id indexes. No rows change at migration time.
create or replace function library.retire_confirmed_duplicate_copy_files(
  expected_library_id bigint, selected_generations jsonb, survivor_generations jsonb
) returns setof bigint
language plpgsql
security definer
set search_path = pg_catalog, library
as $$
begin
  if jsonb_typeof(selected_generations) is distinct from 'array'
     or jsonb_typeof(survivor_generations) is distinct from 'array' then
    return;
  end if;
  if jsonb_array_length(selected_generations) = 0
     or jsonb_array_length(survivor_generations) = 0 then
    return;
  end if;
  perform pg_advisory_xact_lock(hashtext('album-haven:local-inventory-publication'));
  return query
  with expected as materialized (
    select source.selected, generation.*
    from (values (true, selected_generations), (false, survivor_generations))
      as source(selected, generations)
    cross join lateral jsonb_to_recordset(source.generations) generation(
      id bigint, track_id bigint, library_root_id bigint, file_size_bytes bigint,
      modified_at timestamptz, last_seen_at timestamptz)
  ), matched as materialized (
    select files.id, expected.selected, albums.artist_id,
           coalesce(library.duplicate_identity_text(
             coalesce(nullif(albums.metadata ->> 'album_artist', ''), artists.name, '')), '') as release_artist,
           coalesce(library.duplicate_identity_text(albums.title), '') as release_title,
           coalesce(library.duplicate_identity_text(files.metadata #>> '{scan_cache,file_entry,artist}'), '')
             as track_artist
    from expected
    join library.local_track_files files
      on files.id = expected.id and files.track_id = expected.track_id
     and files.library_root_id = expected.library_root_id
     and files.file_size_bytes = expected.file_size_bytes
     and files.modified_at = expected.modified_at and files.last_seen_at = expected.last_seen_at
     and files.scan_cache_stale is false
     and files.metadata #>> '{scan_cache,source}' = 'runtime_scan_cache'
    join library.local_tracks tracks on tracks.id = files.track_id and tracks.library_id = expected_library_id
    join library.local_albums albums on albums.id = tracks.album_id and albums.library_id = expected_library_id
    join library.library_roots roots on roots.id = files.library_root_id
      and roots.library_id = expected_library_id and roots.is_active
    join library.libraries libraries on libraries.id = expected_library_id
      and libraries.name = 'Local Library' and libraries.library_kind = 'local'
    join app.bootstrap_owners owners on owners.account_id = libraries.owner_account_id
      and owners.owner_key = 'local-bootstrap-owner'
    left join library.local_artists artists on artists.id = albums.artist_id and artists.library_id = expected_library_id
    order by files.id
    for update of files, tracks, albums, roots
  ), release_artists as materialized (
    select release_artist,
           case when count(distinct track_artist) = 1 then min(track_artist) end as track_artist,
           array_agg(distinct artist_id) filter (where artist_id is not null) as artist_ids
    from matched
    group by release_artist
  ), family_links as materialized (
    select links.artist_id, links.related_artist_id
    from library.local_artist_family_links_current links
    where links.artist_id in (select artist_id from matched) and links.source_family <> 'folder_derived_runtime'
    union all
    select links.artist_id, links.related_artist_id
    from library.local_artist_family_links links
    where links.artist_id in (select artist_id from matched) and links.source_family <> 'folder_derived_runtime'
  ), validated as (
    select count(*) = jsonb_array_length(selected_generations) + jsonb_array_length(survivor_generations)
       and count(distinct id) = count(*)
       and count(distinct release_title) = 1
       and bool_and(release_artist <> '' and release_title <> '')
       and not exists (
         select 1
         from release_artists left_side
         join release_artists right_side on left_side.release_artist < right_side.release_artist
         where left_side.track_artist is distinct from right_side.release_artist
           and right_side.track_artist is distinct from left_side.release_artist
           and not exists (
             select 1 from family_links
             where (family_links.artist_id = any(left_side.artist_ids)
                    and family_links.related_artist_id = any(right_side.artist_ids))
                or (family_links.artist_id = any(right_side.artist_ids)
                    and family_links.related_artist_id = any(left_side.artist_ids))
           )
       ) as ready
    from matched
  )
  delete from library.local_track_files files
  using matched, validated
  where validated.ready and matched.selected and files.id = matched.id
  returning files.id;
end;
$$;

revoke all on function library.retire_confirmed_duplicate_copy_files(bigint, jsonb, jsonb) from public;
do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant execute on function library.retire_confirmed_duplicate_copy_files(bigint, jsonb, jsonb) to album_haven_app;
  end if;
end;
$$;
