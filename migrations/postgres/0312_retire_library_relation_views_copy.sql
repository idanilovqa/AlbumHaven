-- 0312 (owner approval 2026-11-29, plan U3 with freeze-guard cases 29 and 43): the library's relation views live
-- only in their indexed per-entry rows (library.local_relation_projection_entries for current readers,
-- library.local_relation_compatibility_entries for the legacy contract). Saves and full publications no longer
-- write a whole-library copy into library.libraries.metadata -> 'scan_cache' -> 'relation_views', so a save's
-- commit no longer patches, hashes or rewrites a value that grows with the library.
--
-- This replaces the libraries branch of the capture_gallery_metadata_changes trigger: a relation publication is
-- recognised by the publication marker this transaction recorded in library.local_relation_projection_state,
-- with no comparison against a stored views copy, and any other change to the relation projection marker is
-- journaled exactly as before. Changes to a stored relation_views key are no longer relation evidence.
--
-- Rollback: application builds that read or write metadata.scan_cache.relation_views directly are no longer
-- supported against this schema (owner accepted, 2026-11-29). They would read a frozen or missing copy.
--
-- No backfill: this migration changes no rows and infers nothing. An existing relation_views key stays where it
-- is until the next full publication or scan snapshot rewrites scan_cache without it; until then it is read only
-- as the last legacy publication of a library that has no compatibility entries yet (the one-time compatibility
-- preparation) and by library.local_relation_views for a library with no relation projection at all.
-- library.patch_relation_compatibility_views (0267) is no longer called; it is left in place.

create or replace function library.capture_gallery_metadata_changes()
returns trigger language plpgsql security definer set search_path=pg_catalog as $$
declare source_id bigint; selected_library bigint;
begin
  if tg_table_name in ('local_artists','library_roots') then
    if tg_op='UPDATE' and library.gallery_source_dependency(tg_table_name,to_jsonb(old))
      is not distinct from library.gallery_source_dependency(tg_table_name,to_jsonb(new)) then return null; end if;
    source_id:=case when tg_op='DELETE' then old.id else new.id end;
    selected_library:=case when tg_op='DELETE' then old.library_id else new.library_id end;
    if tg_table_name='local_artists' then
      if exists(select 1 from library.local_albums where artist_id=source_id)
        or exists(select 1 from library.local_tracks where artist_id=source_id)
        or exists(select 1 from library.local_album_featured_artists where artist_id=source_id) then return null; end if;
    else
      if exists(select 1 from library.local_track_files where library_root_id=source_id) then return null; end if;
    end if;
    perform library.mark_relation_album_dirty(selected_library,0);
    return null;
  end if;
  -- The library's relation evidence: its identity, the projection marker and the relations stamp.
  if (old.owner_account_id,old.name,old.library_kind,
      old.metadata #> '{scan_cache,relation_projection,status}',
      old.metadata #> '{scan_cache,relation_projection,builder_version}',
      old.metadata #> '{scan_cache,relation_projection,source_fingerprint}',
      old.metadata #> '{scan_cache,relation_projection,built_from_fingerprint}',
      old.metadata #> '{scan_cache,relations_last_built}')
    is not distinct from (new.owner_account_id,new.name,new.library_kind,
      new.metadata #> '{scan_cache,relation_projection,status}',
      new.metadata #> '{scan_cache,relation_projection,builder_version}',
      new.metadata #> '{scan_cache,relation_projection,source_fingerprint}',
      new.metadata #> '{scan_cache,relation_projection,built_from_fingerprint}',
      new.metadata #> '{scan_cache,relations_last_built}') then return null; end if;
  -- Exempt only the marker of the publication this transaction recorded. Xid8 remains safe across xid wrap,
  -- and records top-level ownership even when publication uses a savepoint.
  if (old.owner_account_id,old.name,old.library_kind) is not distinct from
      (new.owner_account_id,new.name,new.library_kind)
    and old.metadata #> '{scan_cache,relations_last_built}' is not distinct from new.metadata #> '{scan_cache,relations_last_built}'
    and new.metadata #>> '{scan_cache,relation_projection,status}'='ready'
    and exists(select 1 from library.local_relation_projection_state state
      where state.library_id=new.id and state.last_publication_xid=pg_current_xact_id()
        and state.builder_version=new.metadata #>> '{scan_cache,relation_projection,builder_version}'
        and state.source_fingerprint=new.metadata #>> '{scan_cache,relation_projection,source_fingerprint}'
        and state.source_fingerprint=new.metadata #>> '{scan_cache,relation_projection,built_from_fingerprint}')
    then return null;
  end if;
  perform library.mark_relation_album_dirty(new.id,0);
  if old.metadata #> '{scan_cache,relations_last_built}' is distinct from new.metadata #> '{scan_cache,relations_last_built}' then
    perform library.mark_relation_album_dirty(new.id,-1);
  end if;
  if (old.owner_account_id,old.name,old.library_kind,
       old.metadata #> '{scan_cache,relation_projection,builder_version}')
    is distinct from (new.owner_account_id,new.name,new.library_kind,
       new.metadata #> '{scan_cache,relation_projection,builder_version}') then
    perform library.mark_relation_album_dirty(new.id,-1);
    return null;
  end if;
  -- An unrelated fingerprint cannot be justified by some dirty album rows.
  -- An explicit full initializer owns that unproven source contract.
  if not exists(select 1 from library.local_relation_projection_state state
        where state.library_id=new.id
          and state.source_fingerprint=new.metadata #>> '{scan_cache,relation_projection,source_fingerprint}'
          and state.source_fingerprint=new.metadata #>> '{scan_cache,relation_projection,built_from_fingerprint}')
    or (not exists(select 1 from library.local_relation_dirty_albums where library_id=new.id and album_id>0)
      and new.metadata #>> '{scan_cache,relation_projection,status}' is distinct from 'ready') then
    perform library.mark_relation_album_dirty(new.id,-1);
  end if;
  return null;
end $$;
