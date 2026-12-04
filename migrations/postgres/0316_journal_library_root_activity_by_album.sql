-- 0316 (FTC-LIBROOTS-026, owner-reported 2026-11-29): removing a library root in Settings deactivates its row,
-- and its albums must leave the gallery, search, the Artist Tree and Problematic Files; adding the root back brings
-- them back. The readers now skip files under an inactive root, so each album with a file under a root whose
-- activity, kind or path changes is journaled through library.mark_relation_album_dirty (which also marks it for
-- the Problematic Files index). Until now this branch journaled nothing for a root that held files.
--
-- The work is keyed by the changed root (local_track_files_library_root_id_idx): removing or re-adding a root is an
-- explicit user action, and only that root's albums are drained; nothing is rebuilt library-wide. A save that keeps
-- a root as it was changes no dependency and journals nothing. A root with no files still journals album zero.
--
-- No backfill: the migration changes no rows and infers nothing. 0312's body is otherwise unchanged.

create or replace function library.capture_gallery_metadata_changes()
returns trigger language plpgsql security definer set search_path=pg_catalog as $$
declare source_id bigint; selected_library bigint; selected record;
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
    elsif exists(select 1 from library.local_track_files where library_root_id=source_id) then
      -- A root's activity, kind or path decides whether its albums are shown: journal each album with a file
      -- under it (its loose tracks are filtered by root activity where they are read).
      for selected in select distinct tracks.album_id from library.local_track_files files
          join library.local_tracks tracks on tracks.id=files.track_id
          where files.library_root_id=source_id and tracks.album_id is not null
      loop perform library.mark_relation_album_dirty(selected_library,selected.album_id); end loop;
      return null;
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
