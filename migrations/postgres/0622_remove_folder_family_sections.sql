-- depends on: 0620_create_musicbrainz_artist_family.sql
-- Artist Family is no longer guessed from folders: it comes from MusicBrainz relationships,
-- Discogs and hand-made links. The published relations keep the artist list and the aliases; the three sections
-- that held the folder family (family_to_artists, folder_related, sidebar_families) go, from both contracts.
--
-- Nothing else changes: no artist, alias, count, album or link row is touched, nothing is marked for a rebuild, and
-- the builder version stays, so start-up rebuilds nothing. The application build that comes with this migration
-- is required: an older one treats the shorter views as an incomplete projection.
create or replace function library.local_relation_views(selected_library_id bigint, normalized_only boolean default false)
returns jsonb language sql stable parallel safe
set search_path=pg_catalog as $$
  select case when normalized_only or exists(
    select 1 from library.local_relation_projection_state state
    join library.local_relation_compatibility_state compatibility using(library_id)
    where state.library_id=selected_library_id
      and compatibility.current_semantics='current-v11-explicit-collaboration'
      and compatibility.legacy_semantics='legacy-v11-broad-aliases'
      and compatibility.source_fingerprint=state.source_fingerprint
      and compatibility.last_publication_xid=state.last_publication_xid
  ) then jsonb_build_object(
    'artists', coalesce((select jsonb_agg(payload order by sort_key collate "C", entry_key collate "C")
      from library.local_relation_projection_entries where library_id=selected_library_id and section='artists'), '[]'::jsonb),
    'artists_sidebar', coalesce((select jsonb_agg(payload order by sort_key collate "C", entry_key collate "C")
      from library.local_relation_projection_entries where library_id=selected_library_id and section='artists_sidebar'), '[]'::jsonb),
    'alias_to_canonical', coalesce((select jsonb_object_agg(entry_key,payload)
      from library.local_relation_projection_entries where library_id=selected_library_id and section='alias_to_canonical'), '{}'::jsonb),
    'canonical_to_aliases', coalesce((select jsonb_object_agg(entry_key,payload)
      from library.local_relation_projection_entries where library_id=selected_library_id and section='canonical_to_aliases'), '{}'::jsonb)
  )
  when exists(select 1 from library.local_relation_projection_state where library_id=selected_library_id) then null
  else (select metadata #> '{scan_cache,relation_views}' from library.libraries where id=selected_library_id) end;
$$;

create or replace function library.local_relation_compatibility_views(selected_library_id bigint)
returns jsonb language sql stable parallel safe
set search_path = pg_catalog as $$
  select jsonb_build_object(
    'artists', coalesce((select jsonb_agg(payload order by sort_key collate "C", entry_key collate "C")
      from library.local_relation_compatibility_entries where library_id=selected_library_id and section='artists'), '[]'::jsonb),
    'artists_sidebar', coalesce((select jsonb_agg(payload order by sort_key collate "C", entry_key collate "C")
      from library.local_relation_compatibility_entries where library_id=selected_library_id and section='artists_sidebar'), '[]'::jsonb),
    'alias_to_canonical', coalesce((select jsonb_object_agg(entry_key,payload)
      from library.local_relation_compatibility_entries where library_id=selected_library_id and section='alias_to_canonical'), '{}'::jsonb),
    'canonical_to_aliases', coalesce((select jsonb_object_agg(entry_key,payload)
      from library.local_relation_compatibility_entries where library_id=selected_library_id and section='canonical_to_aliases'), '{}'::jsonb)
  );
$$;

-- Not called since 0312; it still names the sections.
drop function if exists library.patch_relation_compatibility_views(bigint, jsonb, jsonb);

delete from library.local_relation_projection_entries
  where section in ('family_to_artists', 'folder_related', 'sidebar_families');
delete from library.local_relation_compatibility_entries
  where section in ('family_to_artists', 'folder_related', 'sidebar_families');

-- A scan published just before the update left a receipt that holds the digest of the longer contract; it is
-- compared with the contract as it is read now.
update library.local_relation_compatibility_state
  set pending_scan_receipt = jsonb_set(pending_scan_receipt, '{legacy_digest}',
        to_jsonb(md5(library.local_relation_compatibility_views(library_id)::text)))
  where pending_scan_receipt is not null;
