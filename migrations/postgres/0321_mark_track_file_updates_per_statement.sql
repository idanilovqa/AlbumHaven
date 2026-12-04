-- 0321_mark_track_file_updates_per_statement.sql
-- depends on: 0086_create_root_gallery_projection.sql, 0108_add_scoped_relation_projection.sql,
--   0116_add_problematic_text_corrections.sql, 0188_create_problematic_files_index.sql,
--   0295_keep_loose_track_rows.sql
-- FTC-GALLERY-SOURCES-004 (owner, 2026-12-01: "any seconds of delay after an action is unacceptable"). A rescan
-- that marks a removed root's files missing updates every one of those file rows in one statement. Four
-- triggers ran work per updated row: the relation journal (one dirty-album upsert per file, so an album of 12
-- files was rewritten 12 times), the loose-track marks, the text-correction mirror, and the gallery invalidation,
-- which serialized both sides of every row to JSON. On the 58k-file synthetic library they took about 42 s.
--
-- Each now runs once per UPDATE statement over its transition tables, set-based: the changed rows are compared
-- column by column, and each album (or loose track, or library) is marked once. The marks are the same rows the
-- per-row triggers wrote: the same albums (album zero for a file with no album), tracks and libraries, the same
-- conditions, in the same transaction. Inserts and deletes keep their per-row triggers. No backfill: the
-- migration changes no rows. Rollback: run the per-row definitions from 0086, 0108, 0116 and 0295 again.

-- Relation journal: the albums of every file whose relation inputs changed, once each.
create or replace function library.capture_relation_file_updates()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare selected record;
begin
  for selected in
    with changed as (
      select o.track_id as old_track_id, n.track_id as new_track_id
      from relation_old_files o join relation_new_files n using (id)
      where (o.track_id, o.library_root_id, o.private_path, o.relative_path, o.scan_cache_stale, o.metadata)
        is distinct from (n.track_id, n.library_root_id, n.private_path, n.relative_path, n.scan_cache_stale, n.metadata)
    ), track_ids as (
      select old_track_id as track_id from changed union select new_track_id from changed
    )
    select distinct tracks.library_id, tracks.album_id
    from track_ids join library.local_tracks tracks on tracks.id = track_ids.track_id
    order by 1, 2
  loop perform library.mark_relation_album_dirty(selected.library_id, selected.album_id); end loop;
  return null;
end $$;
revoke all on function library.capture_relation_file_updates() from public;

drop trigger if exists local_files_relation_dirty on library.local_track_files;
create trigger local_files_relation_dirty after insert or delete on library.local_track_files
  for each row execute function library.capture_relation_album_changes();
drop trigger if exists local_files_relation_dirty_update on library.local_track_files;
create trigger local_files_relation_dirty_update after update on library.local_track_files
  referencing old table as relation_old_files new table as relation_new_files
  for each statement execute function library.capture_relation_file_updates();

-- Gallery invalidation: the libraries of every file whose gallery dependency (0110's local_track_files
-- dependency: track, root, paths, stale flag, exception type) changed, without serializing the rows.
create or replace function library.invalidate_gallery_projection_for_file_updates()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare
  affected_id bigint;
  mutation_xid xid8 := pg_current_xact_id();
begin
  for affected_id in
    with changed as (
      select o.track_id as old_track_id, n.track_id as new_track_id
      from gallery_old_rows o full join gallery_new_rows n using (id)
      where (o.id, o.track_id, o.library_root_id, o.private_path, o.relative_path, o.scan_cache_stale,
             o.metadata #> '{scan_cache,file_entry,exception_type}')
        is distinct from (n.id, n.track_id, n.library_root_id, n.private_path, n.relative_path, n.scan_cache_stale,
             n.metadata #> '{scan_cache,file_entry,exception_type}')
    ), track_ids as (
      select old_track_id as track_id from changed union select new_track_id from changed
    )
    select distinct tracks.library_id
    from track_ids join library.local_tracks tracks on tracks.id = track_ids.track_id
    order by 1
  loop
    -- 0086's coalescing: one generation per library per transaction.
    insert into library.gallery_projection_state(library_id, generation, last_invalidation_xid)
      select id, 1, mutation_xid from library.libraries where id = affected_id
    on conflict (library_id) do update
      set generation = library.gallery_projection_state.generation + 1,
          last_invalidation_xid = excluded.last_invalidation_xid
      where library.gallery_projection_state.last_invalidation_xid
        is distinct from excluded.last_invalidation_xid;
  end loop;
  return null;
end $$;
revoke all on function library.invalidate_gallery_projection_for_file_updates() from public;

drop trigger if exists gallery_source_update on library.local_track_files;
create trigger gallery_source_update after update on library.local_track_files
  referencing old table as gallery_old_rows new table as gallery_new_rows
  for each statement execute function library.invalidate_gallery_projection_for_file_updates();

-- Loose tracks: 0295's per-row predicate over the changed rows' two sides, each qualifying track marked once.
create or replace function library.capture_loose_track_file_updates()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare selected record;
begin
  for selected in
    with changed as (
      select o.*, n.track_id as new_track_id, n.library_root_id as new_library_root_id,
        n.private_path as new_private_path, n.scan_file_album as new_file_album, n.metadata as new_metadata
      from loose_old_files o join loose_new_files n using (id)
      where (o.private_path, o.relative_path, o.scan_cache_stale, o.library_root_id, o.track_id,
             o.metadata #> '{scan_cache,file_entry,album}', o.metadata #> '{scan_cache,file_entry,album_artist}',
             o.metadata #> '{scan_cache,file_entry,artist}', o.metadata #> '{scan_cache,file_entry,artists}',
             o.metadata #> '{scan_cache,file_entry,title}', o.metadata #> '{scan_cache,file_entry,genre}',
             o.metadata #> '{scan_cache,file_entry,track_number}', o.metadata #> '{scan_cache,file_entry,disc_number}',
             o.metadata #> '{scan_cache,file_entry,disc_number_raw}', o.metadata #> '{scan_cache,file_entry,total_discs}',
             o.metadata #> '{scan_cache,file_entry,disc_subtitle}', o.metadata #> '{scan_cache,file_entry,year}',
             o.metadata #> '{scan_cache,file_entry,edition}', o.metadata #> '{scan_cache,file_entry,album_rating}',
             o.metadata #> '{scan_cache,file_entry,library_root_category}',
             o.metadata #> '{scan_cache,file_entry,library_category}',
             o.metadata #> '{scan_cache,file_entry,exception_type}',
             o.metadata #> '{scan_cache,file_entry,custom_collection_name}',
             o.metadata #> '{scan_cache,file_entry,local_album_membership_problem}')
        is distinct from
            (n.private_path, n.relative_path, n.scan_cache_stale, n.library_root_id, n.track_id,
             n.metadata #> '{scan_cache,file_entry,album}', n.metadata #> '{scan_cache,file_entry,album_artist}',
             n.metadata #> '{scan_cache,file_entry,artist}', n.metadata #> '{scan_cache,file_entry,artists}',
             n.metadata #> '{scan_cache,file_entry,title}', n.metadata #> '{scan_cache,file_entry,genre}',
             n.metadata #> '{scan_cache,file_entry,track_number}', n.metadata #> '{scan_cache,file_entry,disc_number}',
             n.metadata #> '{scan_cache,file_entry,disc_number_raw}', n.metadata #> '{scan_cache,file_entry,total_discs}',
             n.metadata #> '{scan_cache,file_entry,disc_subtitle}', n.metadata #> '{scan_cache,file_entry,year}',
             n.metadata #> '{scan_cache,file_entry,edition}', n.metadata #> '{scan_cache,file_entry,album_rating}',
             n.metadata #> '{scan_cache,file_entry,library_root_category}',
             n.metadata #> '{scan_cache,file_entry,library_category}',
             n.metadata #> '{scan_cache,file_entry,exception_type}',
             n.metadata #> '{scan_cache,file_entry,custom_collection_name}',
             n.metadata #> '{scan_cache,file_entry,local_album_membership_problem}')
    ), sides as (
      select track_id, library_root_id, private_path, scan_file_album as file_album, metadata as file_metadata
      from changed
      union all
      select new_track_id, new_library_root_id, new_private_path, new_file_album, new_metadata from changed
    )
    select distinct coalesce(tracks.library_id, roots.library_id) as library_id, sides.track_id
    from sides
    left join library.library_roots roots on roots.id = sides.library_root_id
    left join library.local_tracks tracks on tracks.id = sides.track_id
    left join library.local_albums albums on albums.id = tracks.album_id
    where sides.track_id is not null
      and (tracks.id is null
        or library.loose_track_qualifies(sides.file_album, tracks.metadata ->> 'album', albums.title,
             sides.file_metadata, null, null)
        or exists (
          select 1 from library.exception_overrides overrides
          where overrides.library_id = tracks.library_id
            and (overrides.track_id = tracks.id or overrides.track_key = sides.private_path)
            and library.loose_track_qualifies(sides.file_album, tracks.metadata ->> 'album', albums.title,
                  sides.file_metadata, library.loose_override_exception_type(overrides.override_payload),
                  overrides.override_payload)))
    order by 2
  loop perform library.mark_loose_track(selected.library_id, selected.track_id); end loop;
  return null;
end $$;
revoke all on function library.capture_loose_track_file_updates() from public;

drop trigger if exists local_track_files_loose_track_updated on library.local_track_files;
create trigger local_track_files_loose_track_updated after update on library.local_track_files
  referencing old table as loose_old_files new table as loose_new_files
  for each statement execute function library.capture_loose_track_file_updates();

-- Text corrections: 0116 mirrors each file's metadata text_corrections into its own table. The mirror already
-- holds every row's corrections, so only rows whose corrections changed need writing.
create or replace function library.sync_track_file_text_correction_updates()
returns trigger language plpgsql set search_path = pg_catalog as $$
begin
  insert into library.local_track_file_text_corrections (track_file_id, text_corrections)
  select n.id, n.metadata #> '{scan_cache,file_entry,text_corrections}'
  from corrections_old_files o join corrections_new_files n using (id)
  where jsonb_typeof(n.metadata #> '{scan_cache,file_entry,text_corrections}') = 'object'
    and (o.metadata #> '{scan_cache,file_entry,text_corrections}')
      is distinct from (n.metadata #> '{scan_cache,file_entry,text_corrections}')
  on conflict (track_file_id) do update
    set text_corrections = excluded.text_corrections, updated_at = now()
    where library.local_track_file_text_corrections.text_corrections is distinct from excluded.text_corrections;
  delete from library.local_track_file_text_corrections corrections
  using corrections_old_files o join corrections_new_files n using (id)
  where corrections.track_file_id = n.id
    and jsonb_typeof(n.metadata #> '{scan_cache,file_entry,text_corrections}') is distinct from 'object'
    and (o.metadata #> '{scan_cache,file_entry,text_corrections}')
      is distinct from (n.metadata #> '{scan_cache,file_entry,text_corrections}');
  return null;
end $$;

drop trigger if exists local_track_files_sync_text_corrections on library.local_track_files;
create trigger local_track_files_sync_text_corrections after insert on library.local_track_files
  for each row execute function library.sync_local_track_file_text_corrections();
drop trigger if exists local_track_files_sync_text_corrections_update on library.local_track_files;
create trigger local_track_files_sync_text_corrections_update after update on library.local_track_files
  referencing old table as corrections_old_files new table as corrections_new_files
  for each statement execute function library.sync_track_file_text_correction_updates();
